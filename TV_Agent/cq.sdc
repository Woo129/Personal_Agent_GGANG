# Circular_Queue2 timing constraints
# clock: iClk, period 1.2ns (실험에서는 주기만 0.8~1.4ns로 바꿈)
create_clock -name clk -period 1.2 [get_ports iClk]

# input / output delay: 0.2ns
set_input_delay 0.2 -clock clk [get_ports {iDataEn iData* iDelay*}]
set_output_delay 0.2 -clock clk [get_ports {oDataEn oData*}]

# asynchronous reset은 timing 분석에서 제외
set_false_path -from [get_ports iRsn]
