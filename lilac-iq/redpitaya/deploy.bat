@echo off
rem Copy the board software and the bitstream to a Red Pitaya and install them.
rem
rem   deploy.bat <board address> [fixed address/prefix] [path to red_pitaya.bin]
rem
rem   deploy.bat 192.168.10.12
rem   deploy.bat rp-f09c9d.local 192.168.10.12/24      (first time: also set the address)
rem
rem Give the bitstream built for the board's chip (prj\levfbIQ_Z10 for a Zynq 7010,
rem prj\levfbIQ_Z20 for a 7020); it defaults to the Z20 one in RedPitaya-FPGA beside
rem this repository. Without one, the bitstream already on the board is kept.
setlocal
if "%~1"=="" goto :usage
set "RP=root@%~1"
set "REPO=%~dp0.."
set "BIT=%~3"
if "%BIT%"=="" set "BIT=%REPO%\..\RedPitaya-FPGA\prj\levfbIQ_Z20\out\red_pitaya.bin"

echo Copying to %RP% ...
ssh %RP% "mkdir -p /root/levfbiq"
scp "%REPO%\board\levfb_server.py" %RP%:/root/levfbiq/levfb_server.py
if errorlevel 1 goto :fail
scp "%REPO%\board\levfb.html" %RP%:/root/levfbiq/levfb.html
if errorlevel 1 goto :fail
scp "%REPO%\board\spectrum.js" %RP%:/root/levfbiq/spectrum.js
if errorlevel 1 goto :fail
scp "%REPO%\board\levfb_board.py" %RP%:/root/levfbiq/levfb_board.py
if errorlevel 1 goto :fail
scp "%REPO%\board\calibrate.py" %RP%:/root/levfbiq/calibrate.py
if errorlevel 1 goto :fail
scp "%REPO%\board\gauge.py" %RP%:/root/levfbiq/gauge.py
scp "%REPO%\board\shapes.py" %RP%:/root/levfbiq/shapes.py
if errorlevel 1 goto :fail
scp "%REPO%\board\drivesave.py" %RP%:/root/levfbiq/drivesave.py
if errorlevel 1 goto :fail
scp "%REPO%\board\tls.py" %RP%:/root/levfbiq/tls.py
if errorlevel 1 goto :fail
scp "%REPO%\board\auth.py" %RP%:/root/levfbiq/auth.py
if errorlevel 1 goto :fail
scp "%REPO%\board\updater.py" %RP%:/root/levfbiq/updater.py
if errorlevel 1 goto :fail
scp "%REPO%\board\VERSION" %RP%:/root/levfbiq/VERSION
if errorlevel 1 goto :fail
scp "%REPO%\tools\bootstrap.sh" %RP%:/root/levfbiq/bootstrap.sh
if errorlevel 1 goto :fail
scp "%REPO%\board\install_board.sh" %RP%:/root/levfbiq/install_board.sh
if errorlevel 1 goto :fail
scp "%REPO%\model\levfb_model.py" %RP%:/root/levfbiq/levfb_model.py
if errorlevel 1 goto :fail
scp "%REPO%\model\levfb_regs.py" %RP%:/root/levfbiq/levfb_regs.py
if errorlevel 1 goto :fail

if not exist "%BIT%" goto :nobit
scp "%BIT%" %RP%:/root/levfbiq.bit.bin
if errorlevel 1 goto :fail
goto :install
:nobit
echo No bitstream at %BIT%: keeping the one on the board.

:install
ssh %RP% "bash /root/levfbiq/install_board.sh %~2"
if errorlevel 1 goto :fail
rem the page password (asked only if none is set yet)
ssh -t %RP% "python3 /root/levfbiq/auth.py setup"
echo.
echo Finished. Open https://%~1/ (or http://%~1/ to install the board's certificate first)
exit /b 0

:usage
echo Usage: deploy.bat ^<board address^> [fixed address/prefix] [path to red_pitaya.bin]
exit /b 1
:fail
echo.
echo FAILED: see the message above.
exit /b 1
