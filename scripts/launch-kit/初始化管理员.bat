@echo off
title Agent-T 合同审查 · 创建首位管理员
echo ============================================
echo    Agent-T 合同审查 · 创建首位管理员
echo    （整个系统只做这一次）
echo ============================================
echo.
echo 接下来会连上服务器，依次问你：
echo   1. 管理员登录账号（3-64 位英文、数字、点、横线或下划线）
echo   2. 显示姓名（可以用中文）
echo   3. 核对无误后输入 y
echo   4. 设置登录口令，输两遍（至少 12 个字符；输入时屏幕不显示，属正常）
echo.
pause
chcp 65001 >nul
%SystemRoot%\System32\OpenSSH\ssh.exe -t -o StrictHostKeyChecking=yes -o ConnectTimeout=15 root@59.110.13.13 bash /opt/agent-t-builds/bootstrap_first_admin.sh
set BOOTSTRAP_EXIT=%errorlevel%
chcp 936 >nul
echo.
echo ============================================
if "%BOOTSTRAP_EXIT%"=="0" goto bootstrap_ok
echo 【未完成】初始化没有成功（退出码 %BOOTSTRAP_EXIT%）。
echo.
echo 常见原因：
echo   - 连不上服务器：网络问题，稍后再试一次
echo   - 口令不合要求：至少 12 个字符，两次输入必须一致
echo   - 提示「账户系统已初始化」：管理员早就建过了，
echo     直接双击「打开Agent-T.bat」用原账号登录即可，不用再建
echo.
echo 如果反复失败，把上面黑窗口里的原始提示截图发给维护人员。
goto bootstrap_end
:bootstrap_ok
echo 【成功】管理员已创建！
echo 请双击「打开Agent-T.bat」开始使用。
:bootstrap_end
echo ============================================
echo.
pause
