`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// Company: 
// Engineer: 
// 
// Create Date: 2026/07/27 20:48:16
// Design Name: 
// Module Name: Circular_Queue
// Project Name: 
// Target Devices: 
// Tool Versions: 
// Description: 
// 
// Dependencies: 
// 
// Revision:
// Revision 0.01 - File Created
// Additional Comments:
// 
//////////////////////////////////////////////////////////////////////////////////



module Circular_Queue2 #(parameter DEPTH = 10)(
                      input iClk, iRsn, iDataEn,
                      input [15:0] iData,
                      input [$clog2(DEPTH)-1:0] iDelay,
                      output reg oDataEn,
                      output reg [15:0] oData);

integer i;
reg [3:0] Ptr;
reg [15:0] Queue [DEPTH-1:0];
reg QueueEn [DEPTH-1:0];
wire [15:0] wData;
wire wDataEn;

always @(posedge iClk or negedge iRsn) begin
    if(!iRsn) begin
        for(i=0; i<DEPTH; i=i+1) begin
            Queue[i] <= 16'b0;
            QueueEn[i] <= 1'b0;
        end
        Ptr <= 4'h0;
    end
    else if(iDataEn) begin
        Queue[Ptr] <= iData;
        QueueEn[Ptr] <= iDataEn;
            if(Ptr == 4'h9) 
            Ptr <= 4'h0;
        else
            Ptr <= Ptr + 4'h1;
    end
end

assign wData = Queue[(Ptr + 10 - iDelay) % 10];
assign wDataEn = QueueEn[(Ptr + 10 - iDelay) % 10];

always @ (*) begin
        oData = wData;
        oDataEn = wDataEn;
end

endmodule
