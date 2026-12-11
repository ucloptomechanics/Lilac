@echo off
rem Build the levfb bitstream for a STEMlab 125-14, Zynq 7010 (Z10) or 7020 (Z20).
rem Usage, from cmd.exe:   build_windows.bat C:\path\to\RedPitaya-FPGA Z10
rem                        build_windows.bat C:\path\to\RedPitaya-FPGA Z20
rem Needs XILINX_VIVADO set to the Vivado folder that contains bin\vivado.bat, and
rem Python. The project prj\levfb_Z10 or prj\levfb_Z20 is created on first use.
rem Output: prj\levfb_<chip>\out\red_pitaya.bin, plus the reports in the same folder.
setlocal
if "%~1"=="" goto :usage
set "CHIP=%~2"
if /i "%CHIP%"=="Z10" (set "TCL=red_pitaya_vivado_Z10.tcl") else if /i "%CHIP%"=="Z20" (set "TCL=red_pitaya_vivado_Z20_14.tcl") else goto :usage
set "PRJ=levfb_%CHIP%"
if not defined XILINX_VIVADO goto :novivado
if not exist "%XILINX_VIVADO%\bin\vivado.bat" goto :novivado
if not exist "%~1\prj\%PRJ%" python "%~dp0setup_project.py" "%~1" %PRJ% || exit /b 1
cd /d "%~1" || exit /b 1
rem Red Pitaya's script writes the .bin without -force, so it stops if an earlier build's files are
rem there (and would leave the old .bin looking new): clear them first
for %%F in (bit bin prm) do if exist "prj\%PRJ%\out\red_pitaya.%%F" del /q "prj\%PRJ%\out\red_pitaya.%%F"
call "%XILINX_VIVADO%\bin\vivado.bat" -nojournal -mode batch -source %TCL% -tclargs %PRJ%
if errorlevel 1 exit /b 1
if not exist "prj\%PRJ%\out\red_pitaya.bin" (echo The build did not write red_pitaya.bin: see the Vivado messages above. & exit /b 1)
echo.
echo Bitstream (%CHIP%): %CD%\prj\%PRJ%\out\red_pitaya.bin
exit /b 0

:usage
echo Usage: build_windows.bat C:\path\to\RedPitaya-FPGA Z10^|Z20
exit /b 1
:novivado
echo XILINX_VIVADO is not set to a folder containing bin\vivado.bat.
echo Example: set "XILINX_VIVADO=C:\Xilinx\2025.1\Vivado"
exit /b 1
