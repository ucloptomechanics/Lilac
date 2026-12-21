# What a spectrum in the FPGA would cost: synthesises the Xilinx FFT core (xfft 9.1, free with
# Vivado) out of context at Lilac's resolutions, for the Zynq 7010, and prints its LUTs, flip-flops,
# DSPs and block RAMs. Nothing in the project is touched (an in-memory project in a temporary folder).
#
#   cd C:\Users\ucapjs1\Lilac\lilac-iq
#   vivado -mode batch -source tools\fft_ip_estimate.tcl -notrace
#
# About 2 minutes per row. Compare with the build's own report (report_utilization in the
# implemented design) to see what is left: the 7010 has 17,600 LUTs, 80 DSPs and 60 block RAMs
# (36 kb); the 7020 53,200, 220 and 140. A spectrum in the FPGA also needs a window (1 DSP, a
# block RAM or two) and the accumulated power per bin (N/2 bins x ~40 bits: about 9 block RAMs
# at 16384 points), on top of the core.

set part xc7z010clg400-1
set tmp [file normalize [file join [pwd] fft_estimate_tmp]]
file mkdir $tmp
set rows {}
foreach n {4096 16384 65536} {
    foreach arch {radix_2_lite_burst_io radix_2_burst_io pipelined_streaming_io} {
        set name fft_${n}_${arch}
        create_project -in_memory -part $part
        if {[catch {
            create_ip -name xfft -vendor xilinx.com -library ip -version 9.1 -module_name $name -dir $tmp
            set_property -dict [list \
                CONFIG.transform_length $n \
                CONFIG.implementation_options $arch \
                CONFIG.target_clock_frequency 125 \
                CONFIG.input_width 16 \
                CONFIG.phase_factor_width 16 \
                CONFIG.scaling_options unscaled \
                CONFIG.output_ordering bit_reversed_order \
            ] [get_ips $name]
            generate_target {synthesis} [get_ips $name]
            synth_design -top $name -part $part -mode out_of_context -flatten_hierarchy rebuilt
            set u [report_utilization -return_string]
            set lut 0; set ff 0; set dsp 0; set bram 0
            regexp {Slice LUTs\*?\s*\|\s*([0-9.]+)} $u -> lut
            regexp {Slice Registers\s*\|\s*([0-9.]+)} $u -> ff
            regexp {DSPs\s*\|\s*([0-9.]+)} $u -> dsp
            regexp {Block RAM Tile\s*\|\s*([0-9.]+)} $u -> bram
            lappend rows [list $n $arch $lut $ff $dsp $bram]
        } err]} {
            lappend rows [list $n $arch "failed: $err" "" "" ""]
        }
        close_project
    }
}
puts ""
puts [format "%-8s %-24s %8s %8s %6s %10s" points architecture LUTs FFs DSPs "BRAM (36k)"]
foreach r $rows {
    puts [format "%-8s %-24s %8s %8s %6s %10s" {*}$r]
}
puts "(the 7010: 17600 LUTs, 35200 FFs, 80 DSPs, 60 BRAM; the 7020: 53200, 106400, 220, 140)"
file delete -force $tmp
