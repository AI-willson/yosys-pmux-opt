/* Linux only. Load into the measured Yosys process, then exclude its children. */
#include <stdio.h>
#include <stdlib.h>

__attribute__((constructor)) static void main_only(void) {
    unsetenv("LD_PRELOAD");
}

__attribute__((destructor)) static void report_peak(void) {
    /* VmHWM belongs to the current executable's address space. ru_maxrss
       can retain a larger pre-exec footprint from the benchmark controller. */
    FILE *status = fopen("/proc/self/status", "r");
    if (!status)
        return;
    char line[256];
    long kib;
    while (fgets(line, sizeof(line), status)) {
        if (sscanf(line, "VmHWM: %ld kB", &kib) == 1) {
            fprintf(stderr, "MAIN_YOSYS_PEAK_KIB=%ld\n", kib);
            break;
        }
    }
    fclose(status);
}
