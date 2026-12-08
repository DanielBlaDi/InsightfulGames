@echo off
rem Prepara y levanta Insightful Games en Windows (doble clic, o .\iniciar.cmd en una terminal).
rem Todo lo hace iniciar.ps1; este archivo existe porque Windows no deja ejecutar .ps1 con su politica por defecto.
rem Opciones: -IpLan 192.168.x.x   -SinArrancar   -RenovarCertificado
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0iniciar.ps1" %*
exit /b %errorlevel%
