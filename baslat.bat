@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"
title openMCP

REM ---------------------------------------------------------------------------
REM openMCP baslatici. Her sunucu kendi penceresinde acilir; pencereyi kapatmak
REM o sunucuyu durdurur. Kimlik ~/.codex/auth.json'dan gelir.
REM ---------------------------------------------------------------------------

set "WEB_PORT=8770"
set "PROXY_PORT=8788"

where python >nul 2>nul
if errorlevel 1 (
    echo *** Python bulunamadi. Python 3.11+ kurup PATH'e ekle.
    pause
    exit /b 1
)
python -c "import websockets" >nul 2>nul
if errorlevel 1 (
    echo websockets paketi kuruluyor...
    python -m pip install --quiet "websockets>=15"
    if errorlevel 1 (
        echo *** websockets kurulamadi.
        pause
        exit /b 1
    )
)

:menu
cls
echo ============================================================
echo   openMCP
echo ------------------------------------------------------------
echo   1. Web arayuzu        http://127.0.0.1:%WEB_PORT%   (galeri, /voice)
echo   2. Proxy              http://127.0.0.1:%PROXY_PORT%/v1   (Claude Code, Codex, Cline...)
echo   3. Web + Proxy birlikte
echo   4. Hesaplar           listele
echo   5. Tarayicida giris   yeni hesap ekle
echo   6. Kota durumu
echo   7. Claude Code'a MCP olarak ekle
echo   8. Proxy baglanti ayarlarini goster
echo   9. Testleri calistir
echo   0. Cikis
echo ============================================================
set "CHOICE="
set /p "CHOICE=Secim: "

if "%CHOICE%"=="1" goto web
if "%CHOICE%"=="2" goto proxy
if "%CHOICE%"=="3" goto both
if "%CHOICE%"=="4" goto accounts
if "%CHOICE%"=="5" goto login
if "%CHOICE%"=="6" goto usage
if "%CHOICE%"=="7" goto mcp
if "%CHOICE%"=="8" goto proxyhelp
if "%CHOICE%"=="9" goto tests
if "%CHOICE%"=="0" exit /b 0
goto menu

:web
start "openMCP web" cmd /k python -m openmcp web --port %WEB_PORT%
timeout /t 2 >nul
start "" "http://127.0.0.1:%WEB_PORT%"
goto menu

:proxy
start "openMCP proxy" cmd /k python -m openmcp proxy --port %PROXY_PORT%
goto proxyhelp

:both
start "openMCP web" cmd /k python -m openmcp web --port %WEB_PORT%
start "openMCP proxy" cmd /k python -m openmcp proxy --port %PROXY_PORT%
timeout /t 2 >nul
start "" "http://127.0.0.1:%WEB_PORT%"
goto proxyhelp

:accounts
python -m openmcp accounts
pause
goto menu

:login
python -m openmcp accounts login
pause
goto menu

:usage
python -m openmcp usage
pause
goto menu

:mcp
where claude >nul 2>nul
if errorlevel 1 (
    echo *** claude komutu bulunamadi.
    pause
    goto menu
)
claude mcp add openmcp -s user -e "PYTHONPATH=%CD%" -- python -m openmcp mcp
echo.
echo Eklendi. Claude Code'u yeniden baslatinca openmcp araclari gorunur.
pause
goto menu

:proxyhelp
echo.
echo ------------------------------------------------------------
echo  Claude Code (PowerShell):
echo    $env:ANTHROPIC_BASE_URL   = "http://127.0.0.1:%PROXY_PORT%"
echo    $env:ANTHROPIC_AUTH_TOKEN = "sk-local"
echo    $env:ANTHROPIC_MODEL      = "gpt-6.2-sol"
echo    $env:ANTHROPIC_DEFAULT_HAIKU_MODEL = "gpt-6.2-sol"
echo.
echo  Codex CLI (config.toml):
echo    model_provider = "openmcp"
echo    [model_providers.openmcp]
echo    name = "openMCP"
echo    base_url = "http://127.0.0.1:%PROXY_PORT%/v1"
echo    wire_api = "responses"
echo    env_key = "OPENMCP_KEY"      ^(degeri herhangi bir sey olabilir^)
echo.
echo  OpenAI uyumlu araclar (Cline, Kilo Code, Continue...):
echo    Base URL: http://127.0.0.1:%PROXY_PORT%/v1    API key: sk-local
echo ------------------------------------------------------------
pause
goto menu

:tests
python -m unittest discover -s tests -t .
pause
goto menu
