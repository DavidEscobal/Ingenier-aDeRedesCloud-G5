@echo off
rem Prueba 3 del plan de pruebas: ejecuta las pruebas automaticas de UN modulo, mostrando el nombre de cada prueba.
rem Uso (desde la carpeta del repositorio, en cmd):
rem   scripts\pruebas_modulo.cmd preparar      (una sola vez: crea .venv con las dependencias de los servicios)
rem   scripts\pruebas_modulo.cmd iam | gateway | slices | topology | placement | monitoring | imagenes ^
rem                              | platform | openstack | todo
setlocal
cd /d "%~dp0.."
set "PY=.venv\Scripts\python.exe"
set "APP=services\gateway\src;services\iam-service\src;services\slice-manager\src;services\topology-manager\src;services\image-catalog\src;services\vm-placement\src;services\monitoring\src;tests\app;."
set "CORE=tools\winshim;tests;."

if /i "%1"=="preparar" (
  python -m venv .venv || exit /b 1
  for /d %%d in (services\*) do if exist "%%d\requirements.lock" "%PY%" -m pip install -q -r "%%d\requirements.lock" || exit /b 1
  echo Entorno listo en .venv
  exit /b 0
)
if not exist "%PY%" (
  echo Falta el entorno de pruebas. Ejecuta primero: scripts\pruebas_modulo.cmd preparar
  exit /b 1
)

if /i "%1"=="iam"        call :app "IAM (usuarios, roles, tokens, auditoria)" test_iam & goto :fin
if /i "%1"=="gateway"    call :app "API Gateway (login, seguridad, limites)" test_bootstrap & goto :fin
if /i "%1"=="slices"     call :app "Slice Manager (ciclo de vida, permisos, placement integrado)" test_slices test_slice_placement & goto :fin
if /i "%1"=="topology"   call :app "Topology Manager (generadores, borradores)" test_topology & goto :fin
if /i "%1"=="placement"  call :app "VM Placement (algoritmo y servicio)" test_placement & goto :fin
if /i "%1"=="monitoring" call :app "Monitoreo" test_monitoring & goto :fin
if /i "%1"=="imagenes"   call :app "Image Catalog" test_images & goto :fin
if /i "%1"=="platform"   call :core "Platform Manager (motor, reservas, driver Linux, agente)" tests.test_cluster tests.test_linux_adapter tests.test_store_provider tests.test_platform_container tests.test_ex1 & goto :fin
if /i "%1"=="openstack"  call :core "Driver de OpenStack (Keystone, Nova, Neutron, Glance)" tests.test_openstack_driver tests.test_openstack_images tests.test_openstack_session & goto :fin
if /i "%1"=="todo" (
  call :core "Nucleo y drivers" & "%PY%" -m unittest discover -s tests
  call :app "Microservicios" & "%PY%" -m unittest discover -s tests/app
  goto :fin
)
echo Modulo desconocido: %1
echo Opciones: iam gateway slices topology placement monitoring imagenes platform openstack todo
exit /b 1

:app
echo.
echo ===== Pruebas del modulo: %~1 =====
set "PYTHONPATH=%APP%"
shift
if "%~1"=="" exit /b 0
"%PY%" -W ignore -m unittest -v %1 %2 %3 %4 %5
exit /b %errorlevel%

:core
echo.
echo ===== Pruebas del modulo: %~1 =====
set "PYTHONPATH=%CORE%"
shift
if "%~1"=="" exit /b 0
"%PY%" -W ignore -m unittest -v %1 %2 %3 %4 %5
exit /b %errorlevel%

:fin
endlocal
