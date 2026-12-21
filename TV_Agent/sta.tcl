# ===== 2 phase: input read =====
#read_liberty /data/lib/nangate45_typ.lib
#read_verilog /data/out/cq_netlist.v
#link_design Circular_Queue2
#read_sdc /data/cq.sdc

read_liberty /data/lib/nangate45_typ.lib
read_verilog /data/out/cq_netlist.v
link_design Circular_Queue2
read_sdc /data/cq.sdc

# exclude constraints checks
check_setup -verbose

# ===== 3 phase: screen report =====
report_checks -path_delay max -fields {slew cap fanout} -digits 3 -slack_max 0 -group_path_count 50
report_wns
report_tns

# ===== 4 phase: save file =====
report_checks -path_delay max -fields {slew cap fanout} -digits 3 -slack_max 0 -group_path_count 50 > /data/out/cq_timing.rpt
report_wns > /data/out/cq_summary.rpt
report_tns >> /data/out/cq_summary.rpt
