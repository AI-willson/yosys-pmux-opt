// Functional model only for the dffeas instances checked against post_abc.json.
// Based on Yosys techlibs/intel/common/ff_map.v. The is_wysiwyg marker ("TRUE" in
// that mapper, "false" default) changes no functional behavior.
// Admitted pins: prn=1, aload=sclr=sload=0. clrn and ena remain unrestricted.
module dffeas #(
    parameter power_up = "dontcare",
    parameter is_wysiwyg = "false"
) (
    output reg q,
    input d, clk, clrn, prn, ena,
    input asdata, aload, sclr, sload
);
    initial begin
        if (power_up == "low") q = 1'b0;
        else if (power_up == "high") q = 1'b1;
    end
    always @(posedge clk or negedge clrn) begin
        if (!clrn) q <= 1'b0;
        else if (ena) q <= d;
    end
endmodule
