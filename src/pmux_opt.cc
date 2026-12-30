// Optimize multiplexer networks and share arithmetic across PMUX branches.
#include "kernel/yosys.h"
#include "kernel/sigtools.h"
#include "kernel/ffinit.h"

USING_YOSYS_NAMESPACE
PRIVATE_NAMESPACE_BEGIN

// Permute RD_ADDR and the word indices in INIT together so every address
// still reads its original word.
int reorder_constant_roms(Module *module, const std::string &order, bool inspect)
{
    if (order.empty())
        return 0;
    int changed = 0;
    for (Cell *cell : module->selected_cells()) {
        if (cell->type != ID($mem_v2) || cell->get_bool_attribute(ID::keep))
            continue;
        const int abits = cell->getParam(ID::ABITS).as_int();
        const int size = cell->getParam(ID::SIZE).as_int();
        const int width = cell->getParam(ID::WIDTH).as_int();
        if (abits < 2 || abits > 9 || GetSize(order) != abits ||
            size != (1 << abits) || size <= 0 || width <= 0 ||
            cell->getParam(ID::OFFSET).as_int() != 0 ||
            cell->getParam(ID::WR_PORTS).as_int() != 0 ||
            cell->getParam(ID::RD_PORTS).as_int() != 1 ||
            cell->getParam(ID::RD_CLK_ENABLE).as_int() != 0)
            continue;
        const Const init = cell->getParam(ID::INIT);
        const SigSpec address = cell->getPort(ID::RD_ADDR);
        if (!init.is_fully_def() || GetSize(init) != width * size ||
            GetSize(address) != abits)
            continue;
        pool<int> seen;
        std::vector<int> permutation;
        for (char digit : order) {
            const int bit = digit - '0';
            if (bit < 0 || bit >= abits || seen.count(bit))
                log_error("Invalid ROM address permutation '%s'.\n", order.c_str());
            seen.insert(bit);
            permutation.push_back(bit);
        }
        bool identity = true;
        for (int bit = 0; bit < abits; ++bit)
            identity &= permutation[bit] == bit;
        if (identity)
            continue;
        log("  %s.%s: reorder %d-bit ROM address as %s%s\n", log_id(module),
            log_id(cell), abits, order.c_str(), inspect ? " (inspection only)" : "");
        ++changed;
        if (inspect)
            continue;
        Const moved = init;
        for (int old_address = 0; old_address < size; ++old_address) {
            int new_address = 0;
            for (int bit = 0; bit < abits; ++bit)
                new_address |= ((old_address >> permutation[bit]) & 1) << bit;
            for (int bit = 0; bit < width; ++bit)
                moved.set(new_address * width + bit, init[old_address * width + bit]);
        }
        SigSpec moved_address;
        for (int bit : permutation)
            moved_address.append(address[bit]);
        cell->setParam(ID::INIT, moved);
        cell->setPort(ID::RD_ADDR, moved_address);
    }
    return changed;
}

// An equality test constrains only the branch it selects. Leave the default
// and other branches independent of that test.
int propagate_selected_constants(Module *module, SigMap &sigmap, bool inspect)
{
    dict<SigBit, dict<SigBit, SigBit>> known_when_selected;
    for (Cell *cell : module->selected_cells()) {
        if (cell->type != ID($eq) || GetSize(cell->getPort(ID::Y)) != 1)
            continue;
        const SigSpec a = sigmap(cell->getPort(ID::A));
        const SigSpec b = sigmap(cell->getPort(ID::B));
        if (GetSize(a) != GetSize(b))
            continue;
        const SigSpec *variable = nullptr, *constant = nullptr;
        if (a.is_fully_def()) {
            variable = &b;
            constant = &a;
        } else if (b.is_fully_def()) {
            variable = &a;
            constant = &b;
        }
        if (!variable)
            continue;
        const SigBit selector = sigmap(cell->getPort(ID::Y))[0];
        auto &known = known_when_selected[selector];
        for (int bit = 0; bit < GetSize(*variable); ++bit)
            if ((*variable)[bit].wire)
                known[(*variable)[bit]] = (*constant)[bit];
    }

    int substitutions = 0;
    for (Cell *cell : module->selected_cells()) {
        if (cell->type != ID($pmux) || cell->get_bool_attribute(ID::keep))
            continue;
        const int width = GetSize(cell->getPort(ID::A));
        const SigSpec selectors = sigmap(cell->getPort(ID::S));
        SigSpec branches = cell->getPort(ID::B);
        if (GetSize(branches) != width * GetSize(selectors))
            continue;
        for (int lane = 0; lane < GetSize(selectors); ++lane) {
            if (!known_when_selected.count(selectors[lane]))
                continue;
            const auto &known = known_when_selected.at(selectors[lane]);
            for (int bit = 0; bit < width; ++bit) {
                const SigBit source = sigmap(branches[lane * width + bit]);
                if (known.count(source) && source != known.at(source)) {
                    if (!inspect)
                        branches[lane * width + bit] = known.at(source);
                    ++substitutions;
                }
            }
        }
        if (!inspect)
            cell->setPort(ID::B, branches);
    }
    return substitutions;
}

// Share a column only if its default bit and every branch bit match.
// This does not require mutually exclusive selectors.
int compact_columns(Module *module, Cell *cell, SigMap &sigmap, bool inspect)
{
    const SigSpec a = sigmap(cell->getPort(ID::A));
    const SigSpec b = sigmap(cell->getPort(ID::B));
    const SigSpec y = cell->getPort(ID::Y);
    const int width = GetSize(a);
    const int lanes = GetSize(cell->getPort(ID::S));
    if (width < 2 || lanes < 1 || cell->get_bool_attribute(ID::keep))
        return 0;

    log_assert(GetSize(y) == width);
    log_assert(GetSize(b) == int64_t(width) * lanes);

    dict<SigSpec, int> column_ids;
    std::vector<int> representatives, owner;

    for (int bit = 0; bit < width; ++bit) {
        SigSpec column(a[bit]);
        for (int lane = 0; lane < lanes; ++lane)
            column.append(b[lane * width + bit]);
        if (!column_ids.count(column)) {
            column_ids[column] = GetSize(representatives);
            representatives.push_back(bit);
        }
        owner.push_back(column_ids.at(column));
    }

    const int new_width = GetSize(representatives);
    if (new_width == width)
        return 0;
    log("  %s.%s: %d -> %d output columns%s\n", log_id(module), log_id(cell),
        width, new_width, inspect ? " (inspection only)" : "");
    if (inspect)
        return width - new_width;

    // Keep one representative per column without changing lane order.
    SigSpec new_a, new_b;
    for (int bit : representatives)
        new_a.append(a[bit]);
    for (int lane = 0; lane < lanes; ++lane)
        for (int bit : representatives)
            new_b.append(b[lane * width + bit]);
    const SigSpec new_y(module->addWire(NEW_ID, new_width));
    cell->setParam(ID::WIDTH, new_width);
    cell->setPort(ID::A, new_a);
    cell->setPort(ID::B, new_b);
    cell->setPort(ID::Y, new_y);
    // Reconnect all original outputs and expose the aliases to later cells.
    for (int bit = 0; bit < width; ++bit) {
        const SigSpec source(new_y[owner[bit]]);
        module->connect(SigSpec(y[bit]), source);
        sigmap.add(SigSpec(y[bit]), source);
    }
    return width - new_width;
}

// Any input of a combinational cell may affect any of its outputs. Stop
// traversal at synchronous flip-flop data paths, but preserve combinational
// paths through transparent latches and asynchronous control/load inputs.
struct CombinationalFanout {
    dict<SigBit, std::vector<Cell *>> users;
    dict<Cell *, SigSpec> outputs;

    static bool is_strictly_clocked_ff(const Cell *cell)
    {
        return cell->type.in(ID($dff), ID($dffe), ID($sdff), ID($sdffe), ID($sdffce));
    }

    static bool is_async_control_ff(const Cell *cell)
    {
        return cell->type.in(ID($adff), ID($adffe), ID($dffsr), ID($dffsre), ID($aldff), ID($aldffe));
    }

    static bool is_async_ff_input(const Cell *cell, IdString port)
    {
        if (cell->type.in(ID($adff), ID($adffe)))
            return port == ID(ARST);
        if (cell->type.in(ID($dffsr), ID($dffsre)))
            return port == ID(SET) || port == ID(CLR);
        if (cell->type.in(ID($aldff), ID($aldffe)))
            return port == ID(ALOAD) || port == ID(AD);
        return false;
    }

    CombinationalFanout(Module *module, SigMap &sigmap)
    {
        for (Cell *cell : module->cells()) {
            if (is_strictly_clocked_ff(cell))
                continue;
            const bool async_ff = is_async_control_ff(cell);
            SigSpec &out = outputs[cell];
            for (auto &port : cell->connections()) {
                auto dir = cell->port_dir(port.first);
                const SigSpec bits = sigmap(port.second);
                if (dir != RTLIL::PD_OUTPUT && (!async_ff || is_async_ff_input(cell, port.first)))
                    for (SigBit bit : bits)
                        if (bit.wire)
                            users[bit].push_back(cell);
                if (dir != RTLIL::PD_INPUT)
                    out.append(bits);
            }
        }
    }

    bool reaches(Cell *source, Cell *target) const
    {
        std::vector<Cell *> pending{source};
        pool<Cell *> visited;
        visited.insert(source);
        while (!pending.empty()) {
            Cell *cell = pending.back();
            pending.pop_back();
            for (SigBit bit : outputs.at(cell)) {
                auto it = users.find(bit);
                if (it == users.end())
                    continue;
                for (Cell *user : it->second) {
                    if (user == target)
                        return true;
                    if (visited.insert(user).second)
                        pending.push_back(user);
                }
            }
        }
        return false;
    }

    // After the final swap muxes, either original input cone can drive both
    // outputs. Account for those new paths when checking subsequent pairs.
    void merge_outputs(Cell *p, Cell *q)
    {
        outputs[p].append(outputs.at(q));
        outputs[q] = outputs.at(p);
    }
};

// Select swapped lanes together and restore their order with two output muxes.
// Keep unmatched lanes and require at least two pairs to offset the swap cost.
int share_swapped_pairs(Module *module, SigMap &sigmap, bool inspect, pool<Cell*> &paired_cells)
{
    std::vector<Cell*> cells;
    for (Cell *cell : module->selected_cells())
        if (cell->type == ID($pmux) && !cell->get_bool_attribute(ID::keep))
            cells.push_back(cell);

    // Candidates must share the default, selectors and at least one branch.
    using GroupKey = std::pair<SigSpec, SigSpec>;
    std::vector<GroupKey> keys(GetSize(cells));
    std::vector<SigSpec> data(GetSize(cells));
    std::vector<int> widths(GetSize(cells), 0);
    dict<GroupKey, dict<SigSpec, std::vector<int>>> by_branch;
    for (int index = 0; index < GetSize(cells); ++index) {
        Cell *cell = cells[index];
        const SigSpec a = sigmap(cell->getPort(ID::A));
        const SigSpec selectors = sigmap(cell->getPort(ID::S));
        const SigSpec branches = sigmap(cell->getPort(ID::B));
        const int width = GetSize(a);
        if (width < 2 || GetSize(selectors) < 4 ||
            GetSize(branches) != width * GetSize(selectors))
            continue;
        widths[index] = width;
        keys[index] = {a, selectors};
        data[index] = branches;
        auto &users = by_branch[keys[index]];
        pool<SigSpec> unique_branches;
        for (int lane = 0; lane < GetSize(selectors); ++lane) {
            SigSpec branch = branches.extract(lane * width, width);
            if (!unique_branches.count(branch)) {
                unique_branches.insert(branch);
                users[branch].push_back(index);
            }
        }
    }

    std::optional<CombinationalFanout> fanout;
    pool<Cell*> used;
    int total_pairs = 0;
    for (int left = 0; left < GetSize(cells); ++left) {
        Cell *p = cells[left];
        if (used.count(p) || widths[left] == 0)
            continue;
        const int width = widths[left];
        const SigSpec &selectors = keys[left].second;
        const SigSpec &p_data = data[left];
        const auto &users = by_branch.at(keys[left]);
        std::vector<int> candidates;
        pool<int> already_listed;
        for (int lane = 0; lane < GetSize(selectors); ++lane) {
            const SigSpec branch = p_data.extract(lane * width, width);
            for (int right : users.at(branch))
                if (right > left && !already_listed.count(right)) {
                    already_listed.insert(right);
                    candidates.push_back(right);
                }
        }
        // Preserve greedy pairing order across branch lookups.
        std::sort(candidates.begin(), candidates.end());
        for (int right : candidates) {
            Cell *q = cells[right];
            if (used.count(q))
                continue;
            // The two output muxes must not drive the same bit.
            pool<SigBit> p_outputs;
            for (SigBit bit : sigmap(p->getPort(ID::Y)))
                p_outputs.insert(bit);
            bool overlapping_outputs = false;
            for (SigBit bit : sigmap(q->getPort(ID::Y)))
                overlapping_outputs = overlapping_outputs || p_outputs.count(bit) != 0;
            if (overlapping_outputs)
                continue;
            const SigSpec &q_data = data[right];
            std::vector<std::pair<int, int>> pairs;
            pool<int> paired;
            for (int i = 0; i < GetSize(selectors); ++i) {
                if (paired.count(i))
                    continue;
                for (int j = i + 1; j < GetSize(selectors); ++j) {
                    if (paired.count(j))
                        continue;
                    if (p_data.extract(i * width, width) == q_data.extract(j * width, width) &&
                        q_data.extract(i * width, width) == p_data.extract(j * width, width)) {
                        pairs.emplace_back(i, j);
                        paired.insert(i);
                        paired.insert(j);
                        break;
                    }
                }
            }
            if (GetSize(pairs) < 2)
                continue;
            // The swap would close a loop even through an unmatched lane.
            if (!fanout)
                fanout.emplace(module, sigmap);
            if (fanout->reaches(p, q) || fanout->reaches(q, p))
                continue;
            fanout->merge_outputs(p, q);
            log("  %s: paired %s and %s across %d lane pairs%s\n", log_id(module),
                log_id(p), log_id(q), GetSize(pairs), inspect ? " (inspection only)" : "");
            total_pairs += GetSize(pairs);
            used.insert(p);
            used.insert(q);
            if (inspect)
                break;
            paired_cells.insert(p);
            paired_cells.insert(q);

            SigSpec grouped_selectors, first_data, second_data;
            SigSpec swap(State::S0);
            pool<int> consumed;
            for (auto [i, j] : pairs) {
                Wire *either = module->addWire(NEW_ID);
                module->addOr(NEW_ID, selectors[i], selectors[j], either);
                grouped_selectors.append(either);
                first_data.append(p_data.extract(i * width, width));
                second_data.append(q_data.extract(i * width, width));
                if (swap == SigSpec(State::S0)) {
                    swap = selectors[j];
                } else {
                    Wire *next = module->addWire(NEW_ID);
                    module->addOr(NEW_ID, swap, selectors[j], next);
                    swap = next;
                }
                consumed.insert(i);
                consumed.insert(j);
            }
            for (int lane = 0; lane < GetSize(selectors); ++lane) {
                if (consumed.count(lane))
                    continue;
                grouped_selectors.append(selectors[lane]);
                first_data.append(p_data.extract(lane * width, width));
                second_data.append(q_data.extract(lane * width, width));
            }

            const SigSpec original_p = p->getPort(ID::Y);
            const SigSpec original_q = q->getPort(ID::Y);
            Wire *selected_first = module->addWire(NEW_ID, width);
            Wire *selected_second = module->addWire(NEW_ID, width);
            p->setPort(ID::B, first_data);
            q->setPort(ID::B, second_data);
            p->setPort(ID::S, grouped_selectors);
            q->setPort(ID::S, grouped_selectors);
            p->setPort(ID::Y, selected_first);
            q->setPort(ID::Y, selected_second);
            p->setParam(ID::S_WIDTH, GetSize(grouped_selectors));
            q->setParam(ID::S_WIDTH, GetSize(grouped_selectors));
            module->addMux(NEW_ID, selected_first, selected_second, swap, original_p);
            module->addMux(NEW_ID, selected_second, selected_first, swap, original_q);
            break;
        }
    }
    return total_pairs;
}

bool valid_mux(Cell *cell, SigMap &sigmap)
{
    if (cell->type != ID($mux) || cell->get_bool_attribute(ID::keep))
        return false;
    const int width = GetSize(cell->getPort(ID::Y));
    return width >= 2 && GetSize(cell->getPort(ID::A)) == width &&
        GetSize(cell->getPort(ID::B)) == width &&
        GetSize(sigmap(cell->getPort(ID::S))) == 1;
}

// Follow A from the root in descending priority. Mask each B selector with
// the negation of all higher-priority selectors so at most one is active.
int merge_priority_chains(Module *module, SigMap &sigmap, bool inspect, bool preserve_priority,
                          int &zero_default_chains)
{
    dict<SigSpec, Cell*> producer;
    pool<SigSpec> ambiguous, consumed_as_a;
    for (Cell *cell : module->selected_cells()) {
        if (!valid_mux(cell, sigmap))
            continue;
        SigSpec output = sigmap(cell->getPort(ID::Y));
        if (producer.count(output))
            ambiguous.insert(output);
        else
            producer[output] = cell;
    }
    for (Cell *cell : module->selected_cells())
        if (valid_mux(cell, sigmap))
            consumed_as_a.insert(sigmap(cell->getPort(ID::A)));

    int converted = 0;
    for (Cell *root : module->selected_cells()) {
        if (!valid_mux(root, sigmap) ||
            consumed_as_a.count(sigmap(root->getPort(ID::Y))))
            continue;
        std::vector<Cell*> chain;
        pool<Cell*> visited;
        Cell *current = root;
        const int width = GetSize(root->getPort(ID::Y));
        while (current && valid_mux(current, sigmap) &&
               GetSize(current->getPort(ID::Y)) == width && !visited.count(current)) {
            visited.insert(current);
            chain.push_back(current);
            const SigSpec next_input = sigmap(current->getPort(ID::A));
            current = ambiguous.count(next_input) || !producer.count(next_input)
                ? nullptr : producer.at(next_input);
        }
        // Shorter chains generally map well without explicit priority masks.
        if (GetSize(chain) < 3)
            continue;
        if (preserve_priority) {
            log("  %s.%s: %d priority muxes preserved%s\n", log_id(module),
                log_id(root), GetSize(chain), inspect ? " (inspection only)" : "");
            continue;
        }
        const SigSpec fallback = sigmap(chain.back()->getPort(ID::A));
        const bool zero_default = fallback == SigSpec(State::S0, width);
        log("  %s.%s: %d priority muxes -> %s%s\n", log_id(module),
            log_id(root), GetSize(chain), zero_default ? "masked balanced OR" : "one PMUX",
            inspect ? " (inspection only)" : "");
        ++converted;
        if (zero_default)
            ++zero_default_chains;
        if (inspect)
            continue;

        SigSpec branches, controls;
        SigSpec no_earlier_selection(State::S1);
        for (int lane = 0; lane < GetSize(chain); ++lane) {
            Cell *cell = chain[lane];
            const SigSpec selection = sigmap(cell->getPort(ID::S));
            SigSpec enabled = selection;
            if (lane != 0) {
                Wire *wire = module->addWire(NEW_ID);
                module->addAnd(NEW_ID, no_earlier_selection, selection, wire);
                enabled = wire;
            }
            controls.append(enabled);
            branches.append(sigmap(cell->getPort(ID::B)));
            if (lane + 1 < GetSize(chain)) {
                Wire *inverted = module->addWire(NEW_ID);
                module->addNot(NEW_ID, selection, inverted);
                if (lane == 0) {
                    no_earlier_selection = inverted;
                } else {
                    Wire *next = module->addWire(NEW_ID);
                    module->addAnd(NEW_ID, no_earlier_selection, inverted, next);
                    no_earlier_selection = next;
                }
            }
        }
        if (zero_default) {
            // With binary selectors all terms vanish when no lane is enabled,
            // so a zero default needs no final guard. X propagation can differ.
            std::vector<SigSpec> terms;
            for (int lane = 0; lane < GetSize(chain); ++lane) {
                SigSpec mask;
                for (int bit = 0; bit < width; ++bit)
                    mask.append(controls[lane]);
                Wire *term = module->addWire(NEW_ID, width);
                module->addAnd(NEW_ID, branches.extract(lane * width, width), mask, term);
                terms.emplace_back(term);
            }
            // Carry an odd term forward to keep the OR depth at ceil(log2(n)).
            while (GetSize(terms) > 2) {
                std::vector<SigSpec> next;
                for (int index = 0; index < GetSize(terms); index += 2) {
                    if (index + 1 == GetSize(terms)) {
                        next.push_back(terms[index]);
                    } else {
                        Wire *combined = module->addWire(NEW_ID, width);
                        module->addOr(NEW_ID, terms[index], terms[index + 1], combined);
                        next.emplace_back(combined);
                    }
                }
                terms.swap(next);
            }
            // Reuse the root to preserve its name, attributes and output.
            root->type = ID($or);
            root->parameters.clear();
            root->setParam(ID::A_SIGNED, false);
            root->setParam(ID::B_SIGNED, false);
            root->setParam(ID::A_WIDTH, width);
            root->setParam(ID::B_WIDTH, width);
            root->setParam(ID::Y_WIDTH, width);
            root->setPort(ID::A, terms[0]);
            root->setPort(ID::B, terms[1]);
            root->unsetPort(ID::S);
            continue;
        }
        root->type = ID($pmux);
        root->parameters.clear();
        root->setParam(ID::WIDTH, width);
        root->setParam(ID::S_WIDTH, GetSize(chain));
        root->setPort(ID::A, fallback);
        root->setPort(ID::B, branches);
        root->setPort(ID::S, controls);
        // Intermediate taps may still be live. Leave dead muxes to opt_clean.
    }
    return converted;
}

struct PmuxArithmeticWorker {
    Module *module;
    SigMap sigmap;
    dict<SigSpec, Cell *> drivers;
    dict<SigBit, pool<Cell *>> users;
    pool<SigBit> kept;
    struct Term { SigSpec signal; bool invert; };
    struct Leaf { SigSpec data; std::vector<Term> path; };
    std::vector<Leaf> leaves;
    pool<Cell *> tree, active;

    explicit PmuxArithmeticWorker(Module *m) : module(m), sigmap(m) {
        for (auto wire : module->wires()) {
            for (auto bit : sigmap(wire)) {
                if (wire->port_output) users[bit].insert(nullptr);
                if (wire->get_bool_attribute(ID::keep)) kept.insert(bit);
            }
        }
        for (auto cell : module->cells()) {
            for (auto &port : cell->connections()) {
                if (cell->input(port.first))
                    for (auto bit : sigmap(port.second)) users[bit].insert(cell);
            }
            if (cell->type.in(ID($pmux), ID($mux), ID($alu))) {
                SigSpec y = sigmap(cell->getPort(ID::Y));
                if (drivers.count(y)) drivers[y] = nullptr;
                else drivers[y] = cell;
            }
        }
    }
    bool protected_output(Cell *cell) {
        if (cell->get_bool_attribute(ID::keep)) return true;
        for (auto bit : sigmap(cell->getPort(ID::Y)))
            if (kept.count(bit)) return true;
        return false;
    }
    bool flatten(SigSpec data, std::vector<Term> path, int width, int depth) {
        if (depth > 12 || GetSize(leaves) >= 64) return false;
        data = sigmap(data);
        auto cell = drivers.count(data) ? drivers.at(data) : nullptr;
        // Flattening a $mux can lose known bits when S is X and A == B.
        if (cell && cell->type == ID($mux)) return false;
        if (!cell || cell->type != ID($pmux)) {
            leaves.push_back({data, path});
            return true;
        }
        if (protected_output(cell) || active.count(cell) || GetSize(data) != width)
            return false;
        SigSpec a = sigmap(cell->getPort(ID::A));
        SigSpec b = sigmap(cell->getPort(ID::B));
        SigSpec s = sigmap(cell->getPort(ID::S));
        if (GetSize(a) != width || GetSize(b) != width * GetSize(s) || GetSize(s) < 1)
            return false;
        tree.insert(cell);
        active.insert(cell);
        auto fallback = path;
        fallback.push_back({s, true});
        if (!flatten(a, fallback, width, depth + 1)) return false;
        for (int i = 0; i < GetSize(s); ++i) {
            auto branch = path;
            branch.push_back({SigSpec(s[i]), false});
            if (!flatten(b.extract(i * width, width), branch, width, depth + 1)) return false;
        }
        active.erase(cell);
        return true;
    }
    bool only_tree_users(SigSpec signal) {
        for (auto bit : sigmap(signal))
            for (auto user : users[bit])
                if (!tree.count(user)) return false;
        return true;
    }
    bool eligible(Cell *cell, int width) {
        if (!cell || cell->type != ID($alu) || protected_output(cell)) return false;
        if (cell->getParam(ID::A_SIGNED).as_bool() || cell->getParam(ID::B_SIGNED).as_bool()) return false;
        for (auto p : {ID::A_WIDTH, ID::B_WIDTH, ID::Y_WIDTH})
            if (cell->getParam(p).as_int() != width) return false;
        auto ci = sigmap(cell->getPort(ID::CI));
        auto bi = sigmap(cell->getPort(ID::BI));
        if (GetSize(ci) != 1 || ci != bi || !ci.is_fully_def()) return false;
        for (auto p : {ID::X, ID::CO})
            for (auto bit : sigmap(cell->getPort(p)))
                if (!users[bit].empty() || kept.count(bit)) return false;
        return only_tree_users(cell->getPort(ID::Y));
    }
    SigSpec condition(const std::vector<Term> &path) {
        SigSpec result(State::S1, 1);
        for (auto &term : path) {
            SigSpec v = term.signal;
            if (GetSize(v) > 1) v = module->ReduceOr(NEW_ID, v);
            if (term.invert) v = module->Not(NEW_ID, v);
            result = module->And(NEW_ID, result, v);
        }
        return result;
    }
    bool apply(Cell *root, bool inspect) {
        int width = GetSize(root->getPort(ID::Y));
        if (width < 8 || width > 256 || protected_output(root)) return false;
        leaves.clear(); tree.clear(); active.clear();
        if (!flatten(root->getPort(ID::Y), {}, width, 0)) return false;
        for (auto cell : tree)
            if (cell != root && !only_tree_users(cell->getPort(ID::Y))) return false;
        pool<Cell *> alus;
        for (auto &leaf : leaves) {
            auto cell = drivers.count(leaf.data) ? drivers.at(leaf.data) : nullptr;
            if (eligible(cell, width)) alus.insert(cell);
        }
        if (GetSize(alus) < 4) return false;
        pool<SigBit> arithmetic_tree_outputs;
        for (auto cell : alus)
            for (auto bit : sigmap(cell->getPort(ID::Y))) arithmetic_tree_outputs.insert(bit);
        for (auto cell : tree)
            for (auto bit : sigmap(cell->getPort(ID::Y))) arithmetic_tree_outputs.insert(bit);
        for (auto cell : tree)
            for (auto bit : sigmap(cell->getPort(ID::S)))
                if (arithmetic_tree_outputs.count(bit)) return false;
        log("PMUX_OPT arithmetic %s.%s: %d ALUs shared across %d selector cells (%d bits)%s.\n",
            log_id(module), log_id(root), GetSize(alus), GetSize(tree), width, inspect ? " (inspection only)" : "");
        if (inspect) return true;

        // Every mutation follows all feasibility checks. A valid PMUX data path
        // selects exactly one leaf; multi-hot undefined behavior is only refined.
        dict<SigSpec, SigSpec> predicates;
        std::vector<SigSpec> order;
        for (auto &leaf : leaves) {
            auto pred = condition(leaf.path);
            if (predicates.count(leaf.data))
                predicates[leaf.data] = module->Or(NEW_ID, predicates.at(leaf.data), pred);
            else { predicates[leaf.data] = pred; order.push_back(leaf.data); }
        }
        SigSpec operand_a, operand_b, arithmetic_s, subtract_s, other_data, other_s;
        for (auto data : order) {
            auto cell = drivers.count(data) ? drivers.at(data) : nullptr;
            auto pred = predicates.at(data);
            if (alus.count(cell)) {
                operand_a.append(sigmap(cell->getPort(ID::A)));
                operand_b.append(sigmap(cell->getPort(ID::B)));
                arithmetic_s.append(pred);
                if (sigmap(cell->getPort(ID::CI)).as_const().as_bool()) subtract_s.append(pred);
            } else { other_data.append(data); other_s.append(pred); }
        }
        SigSpec zero(State::S0, width);
        auto a = module->Pmux(NEW_ID, zero, operand_a, arithmetic_s);
        auto b = module->Pmux(NEW_ID, zero, operand_b, arithmetic_s);
        SigSpec sub = GetSize(subtract_s) ? module->ReduceOr(NEW_ID, subtract_s) : SigSpec(State::S0, 1);
        auto shared = module->addCell(NEW_ID, ID($alu));
        shared->setParam(ID::A_SIGNED, 0); shared->setParam(ID::B_SIGNED, 0);
        shared->setParam(ID::A_WIDTH, width); shared->setParam(ID::B_WIDTH, width); shared->setParam(ID::Y_WIDTH, width);
        shared->setPort(ID::A, a); shared->setPort(ID::B, b);
        shared->setPort(ID::CI, sub); shared->setPort(ID::BI, sub);
        auto y = module->addWire(NEW_ID, width);
        shared->setPort(ID::Y, y);
        shared->setPort(ID::X, module->addWire(NEW_ID, width));
        shared->setPort(ID::CO, module->addWire(NEW_ID, width));
        other_data.append(y); other_s.append(module->ReduceOr(NEW_ID, arithmetic_s));
        // Preserve the original root's identity, attributes and output port.
        root->setPort(ID::A, zero); root->setPort(ID::B, other_data); root->setPort(ID::S, other_s);
        root->setParam(ID::S_WIDTH, GetSize(other_s));
        return true;
    }
};

int share_pmux_arithmetic(Design *design, Module *module, bool inspect, int &index_builds)
{
    if (!design->selected_whole_module(module) || module->get_bool_attribute(ID::keep)) return 0;
    int changed = 0;
    std::vector<Cell *> candidates;
    int possible_alus = 0;
    for (auto cell : module->cells()) {
        if (cell->type == ID($alu)) ++possible_alus;
        if (cell->type == ID($pmux) && GetSize(cell->getPort(ID::Y)) >= 8 &&
            GetSize(cell->getPort(ID::Y)) <= 256 && !cell->get_bool_attribute(ID::keep))
            candidates.push_back(cell);
    }
    if (possible_alus < 4 || candidates.empty()) return 0;
    std::unique_ptr<PmuxArithmeticWorker> worker(new PmuxArithmeticWorker(module)); ++index_builds;
    std::vector<Cell *> roots;
    for (auto cell : candidates) {
        bool nested = false;
        for (auto bit : worker->sigmap(cell->getPort(ID::Y)))
            for (auto user : worker->users[bit])
                if (user && user->type.in(ID($pmux), ID($mux))) nested = true;
        if (!nested) roots.push_back(cell);
    }
    // Failed plans leave the graph unchanged and reuse its index.
    int module_changes = 0;
    for (auto root : roots) {
        // Bound graph rebuild work independently of the number of roots.
        if (module_changes >= 32) break;
        if (!worker) { worker.reset(new PmuxArithmeticWorker(module)); ++index_builds; }
        if (worker->apply(root, inspect)) {
            ++changed;
            ++module_changes;
            if (!inspect) worker.reset();
        }
    }
    return changed;
}

// Set only unspecified register bits before FSM recoding or inversion.
// Explicit initial values, reset logic and combinational don't-cares survive.
static void initialize_undefined_registers(Design *design)
{
    for (Module *module : design->selected_modules()) {
        SigMap sigmap(module);
        FfInitVals init(&sigmap, module);
        for (Cell *cell : module->selected_cells()) {
            if (!cell->is_builtin_ff())
                continue;
            for (SigBit bit : cell->getPort(ID::Q)) {
                if (sigmap(bit).wire && init(bit) == State::Sx)
                    init.set_init(bit, State::S0);
            }
        }
    }
}

struct PmuxOptPass : Pass {
    PmuxOptPass() : Pass("pmux_opt", "optimize PMUX columns, branches, priority chains and shared arithmetic") {}

    void help() override
    {
        log("\n");
        log("    pmux_opt [-inspect] [-preserve-priority] [-rom-order <digits>] [selection]\n");
        log("    pmux_opt -init-zero\n");
        log("\n");
        log("Run after proc and before techmap. Merge identical $pmux columns,\n");
        log("propagate equality constants into selected branches and share swapped\n");
        log("lanes between independent $pmux cells. Map the selected, unprotected\n");
        log("$pmux cells in modules with shared lanes to balanced mux trees.\n");
        log("\n");
        log("Rewrite priority chains of at least three $mux cells using mutually\n");
        log("exclusive controls. A zero default uses a balanced OR of masked data\n");
        log("and assumes binary selectors. Other defaults use a $pmux.\n");
        log("\n");
        log("After alumacc, hoist operand selection to share four or more unsigned\n");
        log("add/subtract $alu cells of equal width (8 to 256 bits) in a pure $pmux\n");
        log("tree. This requires a whole-module selection.\n");
        log("\n");
        log("    -inspect\n");
        log("        Report opportunities without modifying the design.\n");
        log("\n");
        log("    -preserve-priority\n");
        log("        Leave existing priority mux chains intact.\n");
        log("\n");
        log("    -rom-order <digits>\n");
        log("        Permute address bits and contents of constant asynchronous ROMs.\n");
        log("        List old bit indices from new LSB to MSB, e.g. 201.\n");
        log("\n");
        log("    -init-zero\n");
        log("        Run alone immediately after proc. Initialize unspecified register\n");
        log("        bits to zero, preserving explicit values and reset logic.\n");
        log("\n");
    }

    void execute(std::vector<std::string> args, Design *design) override
    {
        if (args.size() == 2 && args[1] == "-init-zero") {
            initialize_undefined_registers(design);
            return;
        }
        log_header(design, "Executing PMUX_OPT pass.\n");
        bool inspect = false;
        bool preserve_priority = false;
        std::string rom_order;
        size_t arg = 1;
        for (; arg < args.size(); ++arg) {
            if (args[arg] == "-inspect")
                inspect = true;
            else if (args[arg] == "-preserve-priority")
                preserve_priority = true;
            else if (args[arg] == "-rom-order" && arg + 1 < args.size())
                rom_order = args[++arg];
            else
                break;
        }
        extra_args(args, arg, design);

        int seen = 0, changed = 0, saved = 0, priority_chains = 0, zero_default_chains = 0, constants = 0, paired_lanes = 0, roms = 0;
        int arithmetic_trees = 0, arithmetic_index_builds = 0;
        pool<Cell*> paired_cells;
        for (Module *module : design->selected_modules()) {
            const int arithmetic = share_pmux_arithmetic(design, module, inspect, arithmetic_index_builds);
            arithmetic_trees += arithmetic;
            // Remove dead arithmetic trees before indexing the remaining muxes.
            if (arithmetic && !inspect) Pass::call_on_module(design, module, "opt_clean");
            roms += reorder_constant_roms(module, rom_order, inspect);
            SigMap sigmap(module);
            constants += propagate_selected_constants(module, sigmap, inspect);
            for (Cell *cell : module->selected_cells()) {
                if (cell->type != ID($pmux))
                    continue;
                ++seen;
                const int reduction = compact_columns(module, cell, sigmap, inspect);
                if (reduction) {
                    ++changed;
                    saved += reduction;
                }
            }
            paired_lanes += share_swapped_pairs(module, sigmap, inspect, paired_cells);
            priority_chains += merge_priority_chains(module, sigmap, inspect, preserve_priority,
                                                     zero_default_chains);
        }
        // Column savings count RTLIL bits, independent of the target mapping.
        log("PMUX_OPT seen=%d candidates=%d columns_saved=%d inspect=%d\n",
            seen, changed, saved, int(inspect));
        log("PMUX_OPT priority_chains=%d\n", priority_chains);
        log("PMUX_OPT zero_default_chains=%d\n", zero_default_chains);
        log("PMUX_OPT branch_constants=%d\n", constants);
        log("PMUX_OPT swapped_lane_pairs=%d\n", paired_lanes);
        log("PMUX_OPT reordered_roms=%d\n", roms);
        log("PMUX_OPT arithmetic_trees=%d arithmetic_index_builds=%d\n", arithmetic_trees, arithmetic_index_builds);
        if (paired_lanes && !inspect) {
            // Map all selected, unprotected PMUXes in each affected module
            // together so their control logic can be shared.
            RTLIL::Selection selection = RTLIL::Selection::EmptySelection(design);
            for (Module *module : design->selected_modules()) {
                bool has_pair = false;
                for (Cell *cell : module->selected_cells())
                    has_pair = has_pair || paired_cells.count(cell);
                if (!has_pair)
                    continue;
                for (Cell *cell : module->selected_cells())
                    if (cell->type == ID($pmux) && !cell->get_bool_attribute(ID::keep))
                        selection.select(module, cell);
            }
            design->push_selection(selection);
            Pass::call(design, "pmuxtree");
            design->pop_selection();
        }
    }
} PmuxOptPass;

PRIVATE_NAMESPACE_END
