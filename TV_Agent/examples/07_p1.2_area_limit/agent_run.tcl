read_liberty /data/lib/nangate45_typ.lib
read_verilog /data/out/eco_work.v
link_design Circular_Queue2
read_sdc /data/cq.sdc
puts "=== BEFORE ==="
puts "worst slack -0.125 (원래 리포트 기준)"
puts "tns -1.784 (위반 경로 합)"
puts "=== AFTER ==="
report_worst_slack -max -digits 3
report_tns -digits 3
report_checks -path_delay max -group_path_count 1000 -endpoint_path_count 1 -slack_max 0.005 -fields {slew cap fanout} -digits 3 > /data/out/plan_viol.rpt
