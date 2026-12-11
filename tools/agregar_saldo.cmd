@echo off
rem Agrega saldo de prueba a un usuario de Spawn Cloud (sin pasar por CoDi).
rem Uso:   tools\agregar_saldo.cmd correo@ejemplo.com 100
rem Requiere AWS CLI con credenciales de la cuenta donde esta desplegado el stack.
setlocal

set "EMAIL=%~1"
set "MONTO=%~2"
if "%EMAIL%"=="" (
  echo Uso: tools\agregar_saldo.cmd correo@ejemplo.com 100
  exit /b 1
)
if "%MONTO%"=="" set "MONTO=100"
set "REGION=us-east-1"
set "TABLA=spawncloud"

rem 1) User Pool del stack
for /f "usebackq delims=" %%i in (`aws cloudformation describe-stacks --stack-name SpawnCloudWeb --region %REGION% --query "Stacks[0].Outputs[?OutputKey=='UserPoolId'].OutputValue | [0]" --output text`) do set "POOL=%%i"
if "%POOL%"=="" (
  echo No se encontro el stack SpawnCloudWeb en %REGION%.
  exit /b 1
)

rem 2) El ID del usuario (sub de Cognito) a partir del correo
for /f "usebackq delims=" %%i in (`aws cognito-idp list-users --user-pool-id %POOL% --region %REGION% --filter "email = \"%EMAIL%\"" --query "Users[0].Attributes[?Name=='sub'].Value | [0]" --output text`) do set "USERSUB=%%i"
if "%USERSUB%"=="" goto :nouser
if "%USERSUB%"=="None" goto :nouser

rem 3) Sumar el saldo en centavos (solo pesos enteros)
set /a CENTAVOS=%MONTO%*100
aws dynamodb update-item --region %REGION% --table-name %TABLA% ^
  --key "{\"pk\":{\"S\":\"USER#%USERSUB%\"},\"sk\":{\"S\":\"PROFILE\"}}" ^
  --update-expression "ADD balanceCents :c" ^
  --expression-attribute-values "{\":c\":{\"N\":\"%CENTAVOS%\"}}" ^
  --return-values UPDATED_NEW --query "Attributes.balanceCents.N" --output text > "%TEMP%\spawncloud_saldo.txt"
if errorlevel 1 (
  echo No se pudo actualizar el saldo.
  exit /b 1
)
set /p NUEVO=<"%TEMP%\spawncloud_saldo.txt"
del "%TEMP%\spawncloud_saldo.txt"
echo Listo: se agregaron $%MONTO%.00MXN a %EMAIL%. Saldo ahora: %NUEVO% centavos.
exit /b 0

:nouser
echo No existe un usuario con el correo %EMAIL% (o no ha confirmado su cuenta).
exit /b 1
