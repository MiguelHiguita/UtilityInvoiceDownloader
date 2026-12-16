$ErrorActionPreference = "Continue"
$appDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    $candidate = (& py -3 -c "import sys; print(sys.executable)" 2>$null)
    if ($LASTEXITCODE -eq 0 -and $candidate) { $python = "$candidate".Trim() }
}
if (-not $python -and (Get-Command python -ErrorAction SilentlyContinue)) {
    $python = (Get-Command python).Source
}
if (-not $python) { throw "No se encontro Python: instale Python 3 (py -3 o python en el PATH)." }
Write-Host "Python: $python ($(& $python --version 2>&1))"
& $python -m PyInstaller --version *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Instalando dependencias y PyInstaller..."
    & $python -m pip install -r (Join-Path $appDir "requirements.txt") pyinstaller
    if ($LASTEXITCODE -ne 0) { throw "La instalacion de dependencias fallo con codigo $LASTEXITCODE" }
}
$name = "Descarga Facturas Servicios Publicos"
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$workPath = Join-Path $env:TEMP "pyi_work_$stamp"
$distPath = Join-Path $env:TEMP "pyi_dist_$stamp"
$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path -LiteralPath $csc)) { throw "No se encontro el compilador de C# de .NET Framework: $csc" }
$icon = Get-ChildItem -LiteralPath (Join-Path $appDir "images") -Filter "*.ico" | Select-Object -First 1
if (-not $icon) { throw "No se encontro el icono en la carpeta images." }
& $python -m PyInstaller --noconfirm --clean --workpath $workPath --distpath $distPath (Join-Path $appDir "$name.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller fallo con codigo $LASTEXITCODE" }
$built = Join-Path $distPath $name
if (-not (Test-Path -LiteralPath (Join-Path $built "$name.exe"))) { throw "PyInstaller no genero $name.exe en $built" }
$launcherExe = Join-Path $workPath "launcher.exe"
& $csc /nologo /target:winexe /optimize+ /codepage:65001 "/win32icon:$($icon.FullName)" /reference:System.Windows.Forms.dll /reference:System.Drawing.dll "/out:$launcherExe" (Join-Path $appDir "lanzador\Launcher.cs")
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $launcherExe)) { throw "La compilacion del lanzador fallo con codigo $LASTEXITCODE" }
$publishPath = Join-Path $appDir "app"
New-Item -ItemType Directory -Force -Path $publishPath | Out-Null
$versionPath = Join-Path $publishPath $stamp
Copy-Item -LiteralPath $built -Destination $versionPath -Recurse -Force
if (-not (Test-Path -LiteralPath (Join-Path $versionPath "$name.exe"))) { throw "La publicacion en $versionPath quedo incompleta." }
$currentTemp = Join-Path $publishPath "current.txt.tmp"
Set-Content -LiteralPath $currentTemp -Value $stamp -Encoding Ascii
Move-Item -LiteralPath $currentTemp -Destination (Join-Path $publishPath "current.txt") -Force
Write-Host "Version publicada: $versionPath"
$target = Join-Path $appDir "$name.exe"
try {
    if ((Test-Path -LiteralPath $target) -and (Get-Item -LiteralPath $target).Length -gt 1MB) {
        $oldDir = Join-Path $appDir "_exe_anterior"
        New-Item -ItemType Directory -Force -Path $oldDir | Out-Null
        $oldTarget = Join-Path $oldDir "$name.exe"
        if (Test-Path -LiteralPath $oldTarget) { $oldTarget = Join-Path $oldDir "$name`_$stamp.exe" }
        Move-Item -LiteralPath $target -Destination $oldTarget -ErrorAction Stop
        Write-Host "Ejecutable anterior movido a: $oldTarget"
    }
    Copy-Item -LiteralPath $launcherExe -Destination $target -Force -ErrorAction Stop
} catch {
    Remove-Item -LiteralPath $workPath, $distPath -Recurse -Force -ErrorAction SilentlyContinue
    throw "No se pudo reemplazar el ejecutable (cierre la aplicacion si esta abierta e intente de nuevo; la version nueva ya quedo publicada en $versionPath): $($_.Exception.Message)"
}
Get-ChildItem -LiteralPath $publishPath -Directory | Where-Object { $_.Name -match '^\d{8}_\d{6}$' } | Sort-Object Name -Descending | Select-Object -Skip 2 | ForEach-Object {
    Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $_.FullName) { Write-Host "No se pudo borrar la version anterior (en uso): $($_.FullName)" }
}
Remove-Item -LiteralPath $workPath, $distPath -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "Lanzador listo: $target"
