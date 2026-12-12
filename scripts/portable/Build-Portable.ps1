[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string] $OutputDirectory,
    [string] $ElectronDirectory,
    [string] $XtermDirectory,
    [string] $MinGitArchive,
    [string] $PythonDirectory,
    [string] $BuildPython
)

$ErrorActionPreference = 'Stop'
$source = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$output = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
if (Test-Path -LiteralPath $output) {
    throw "Choose a new output directory: $output"
}
if (!$ElectronDirectory) { $ElectronDirectory = Join-Path $source 'desktop/node_modules/electron/dist' }
if (!$XtermDirectory) { $XtermDirectory = Join-Path $source 'desktop/node_modules/@xterm' }
$ElectronDirectory = (Resolve-Path -LiteralPath $ElectronDirectory).Path
$XtermDirectory = (Resolve-Path -LiteralPath $XtermDirectory).Path

$desktopPackage = Get-Content -LiteralPath (Join-Path $source 'desktop/package.json') -Raw | ConvertFrom-Json
$electronVersion = (Get-Content -LiteralPath (Join-Path $ElectronDirectory 'version') -Raw).Trim()
if ($electronVersion -ne $desktopPackage.devDependencies.electron) {
    throw "Electron distribution version does not match desktop/package.json: $electronVersion"
}

$gitVersion = '2.56.1.2'
$gitSource = 'https://github.com/git-for-windows/git/releases/tag/v2.56.1.windows.2'
$gitUrl = "https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/MinGit-$gitVersion-64-bit.zip"
$gitHash = 'E9A9CAD9BE796C049D2BF709AADB728D85615011675B8E0C67548BDA66F30D28'
$parent = Split-Path -Parent $output
New-Item -Path $parent -ItemType Directory -Force | Out-Null
$staging = Join-Path $parent ('.thinkflow-build-' + [Guid]::NewGuid().ToString('N'))
$package = Join-Path $staging 'package'
New-Item -Path $package -ItemType Directory | Out-Null

function Copy-ProjectFile([string] $RelativePath) {
    Copy-Item -LiteralPath (Join-Path $source $RelativePath) -Destination (Join-Path $package $RelativePath)
}

try {
    New-Item -Path (Join-Path $package 'src'), (Join-Path $package 'desktop'),
        (Join-Path $package 'desktop/node_modules/@xterm'), (Join-Path $package '.runtime'),
        (Join-Path $package 'workspace') -ItemType Directory | Out-Null
    foreach ($file in @(
        'run.py', 'thinkflow-portable.bat', 'thinkflow-desktop.bat', 'portable-environment.bat',
        'README-PORTABLE.md', 'LICENSE', '.env.example', 'config.example.json',
        'desktop/package.json', 'desktop/main.cjs', 'desktop/backend.cjs', 'desktop/navigation.cjs',
        'desktop/settings.cjs', 'desktop/preload.cjs'
    )) {
        Copy-ProjectFile $file
    }
    foreach ($directory in @('src', 'src/memory')) {
        $null = [IO.Directory]::CreateDirectory((Join-Path $package $directory))
        Get-ChildItem -LiteralPath (Join-Path $source $directory) -Filter '*.py' -File | ForEach-Object {
            Copy-ProjectFile (Join-Path $directory $_.Name)
        }
    }
    foreach ($directory in @('src/skills', 'desktop/renderer', 'desktop/vendor')) {
        Copy-Item -LiteralPath (Join-Path $source $directory) -Destination (Join-Path $package $directory) -Recurse
    }
    foreach ($name in @('xterm', 'addon-fit')) {
        $module = Join-Path $XtermDirectory $name
        $metadata = Get-Content -LiteralPath (Join-Path $module 'package.json') -Raw | ConvertFrom-Json
        $expected = $desktopPackage.dependencies.PSObject.Properties["@xterm/$name"].Value
        if ($metadata.version -ne $expected) {
            throw "The bundled @xterm/$name version does not match desktop/package.json."
        }
        $target = Join-Path $package "desktop/node_modules/@xterm/$name"
        New-Item -Path $target -ItemType Directory | Out-Null
        foreach ($file in @('package.json', 'LICENSE', 'lib')) {
            Copy-Item -LiteralPath (Join-Path $module $file) -Destination $target -Recurse
        }
        if ($name -eq 'xterm') {
            Copy-Item -LiteralPath (Join-Path $module 'css') -Destination $target -Recurse
        }
    }
    Copy-Item -LiteralPath $ElectronDirectory -Destination (Join-Path $package '.runtime/electron') -Recurse

    $pythonTarget = Join-Path $package '.runtime/python'
    if ($PythonDirectory) {
        Copy-Item -LiteralPath (Resolve-Path -LiteralPath $PythonDirectory).Path -Destination $pythonTarget -Recurse
    } else {
        $pythonOptions = @{ Destination = $pythonTarget }
        if ($BuildPython) { $pythonOptions.BuildPython = $BuildPython }
        & (Join-Path $PSScriptRoot 'Prepare-PortablePython.ps1') @pythonOptions
    }
    $python = Join-Path $pythonTarget 'python.exe'
    $pythonVersion = & $python -B -X utf8 -c 'import platform, httpx, rich, prompt_toolkit, pathspec, winpty, src.desktop_service; print(platform.python_version())'
    if ($LASTEXITCODE -ne 0) { throw 'The bundled Python could not import the application and its dependencies.' }

    if (!$MinGitArchive) {
        $MinGitArchive = Join-Path $staging "MinGit-$gitVersion-64-bit.zip"
        Invoke-WebRequest -UseBasicParsing -Uri $gitUrl -OutFile $MinGitArchive
    }
    if ((Get-FileHash -LiteralPath $MinGitArchive -Algorithm SHA256).Hash -ne $gitHash) {
        throw 'MinGit SHA-256 verification failed.'
    }
    $gitTarget = Join-Path $package '.runtime/git'
    Expand-Archive -LiteralPath $MinGitArchive -DestinationPath $gitTarget
    & (Join-Path $gitTarget 'cmd/git.exe') --version
    if ($LASTEXITCODE -ne 0) { throw 'The bundled MinGit could not start.' }

    @(
        "CPython $pythonVersion (Windows x64 embedded distribution) - https://www.python.org/downloads/"
        "Electron $electronVersion (Windows x64) - https://github.com/electron/electron/releases/tag/v$electronVersion"
        "MinGit $gitVersion (Windows x64) - $gitSource"
    ) | Set-Content -LiteralPath (Join-Path $package 'PORTABLE-RUNTIMES.txt') -Encoding utf8
    [IO.Directory]::Move($package, $output)
    Write-Host "Portable ThinkFlow: $output"
} finally {
    if (Test-Path -LiteralPath $staging) {
        Remove-Item -LiteralPath $staging -Recurse -Force
    }
}
