@echo off
rem Build the levfbIQ bitstream for a STEMlab 125-14, Zynq 7010 (Z10) or 7020 (Z20).
rem Usage, from cmd.exe:   build_windows.bat C:\path\to\RedPitaya-FPGA Z10
rem                        build_windows.bat C:\path\to\RedPitaya-FPGA Z20
rem                        build_windows.bat C:\path\to\RedPitaya-FPGA Z10 3          (3 channels)
rem                        build_windows.bat C:\path\to\RedPitaya-FPGA Z20 6          (6 channels, Z20 only)
rem                        build_windows.bat C:\path\to\RedPitaya-FPGA Z10 5 lean     (no notches, no Butterworth/Bessel)
rem                        build_windows.bat C:\path\to\RedPitaya-FPGA Z10 5 nonotch  (no notches)
rem Needs XILINX_VIVADO set to the Vivado folder that contains bin\vivado.bat, and
rem Python. The project prj\levfbIQ_Z10 or prj\levfbIQ_Z20 (prj\levfbIQ_Z10_3ch with 3 channels)
rem is created on first use. Output: prj\<project>\out\red_pitaya.bin, plus the reports there.
setlocal
if "%~1"=="" goto :usage
set "CHIP=%~2"
if /i "%CHIP%"=="Z10" (set "TCL=red_pitaya_vivado_Z10.tcl") else if /i "%CHIP%"=="Z20" (set "TCL=red_pitaya_vivado_Z20_14.tcl") else goto :usage
set "NCH=%~3"
if "%NCH%"=="" set "NCH=5"
if not "%NCH%"=="5" if not "%NCH%"=="3" if not "%NCH%"=="6" goto :usage
if "%NCH%"=="6" if /i not "%CHIP%"=="Z20" (echo 6 channels need the Z20 ^(the 7010 is too small^) & exit /b 1)
set "PRJ=levfbIQ_%CHIP%"
if "%NCH%"=="3" set "PRJ=levfbIQ_%CHIP%_3ch"
if "%NCH%"=="6" set "PRJ=levfbIQ_%CHIP%_6ch"
set "FEAT=%~4"
if "%FEAT%"=="" set "FEAT=full"
if /i not "%FEAT%"=="full" if /i not "%FEAT%"=="lean" if /i not "%FEAT%"=="nonotch" goto :usage
if /i not "%FEAT%"=="full" set "PRJ=%PRJ%_%FEAT%"
if not defined XILINX_VIVADO goto :novivado
if not exist "%XILINX_VIVADO%\bin\vivado.bat" goto :novivado
if not exist "%~1\prj\%PRJ%" python "%~dp0setup_project.py" "%~1" %PRJ% %NCH% %FEAT% || exit /b 1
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
echo Usage: build_windows.bat C:\path\to\RedPitaya-FPGA Z10^|Z20 [5^|3^|6] [full^|lean^|nonotch]   (6: Z20 only)
exit /b 1
:novivado
echo XILINX_VIVADO is not set to a folder containing bin\vivado.bat.
echo Example: set "XILINX_VIVADO=C:\Xilinx\2025.1\Vivado"
exit /b 1
