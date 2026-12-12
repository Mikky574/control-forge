#Requires -Version 5.1
[CmdletBinding(PositionalBinding = $false)]
param(
    [Parameter(Mandatory = $true)] [string] $JobPath,
    [Parameter(Mandatory = $true)] [string] $OutputPath
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false

function Get-AbsoluteFilePath([string] $Path, [string] $Extension, [switch] $Existing) {
    $driveAbsolute = $Path -match '^[A-Za-z]:[\\/]'
    $shareAbsolute = $Path -match '^\\\\(?![?.][\\/])[^\\/]+[\\/][^\\/]+[\\/]'
    $tail = if ($driveAbsolute) { $Path.Substring(2) } else { $Path }
    if ((!$driveAbsolute -and !$shareAbsolute) -or $tail -match '[\x00-\x1f\x7f:<>"|?*]' -or
        [IO.Path]::GetExtension($Path) -ine $Extension) {
        throw 'Expected an absolute Windows file path with the required extension.'
    }
    $fullPath = [IO.Path]::GetFullPath($Path)
    if ($Existing -and !(Test-Path -LiteralPath $fullPath -PathType Leaf)) {
        throw 'Input file or bound CDP program does not exist.'
    }
    return $fullPath
}

$request = Get-AbsoluteFilePath -Path $JobPath -Extension '.json' -Existing
$result = Get-AbsoluteFilePath -Path $OutputPath -Extension '.json'
if ($request -ieq $result) { throw 'The CDP request and result must be separate files.' }

$bindingPath = Join-Path -Path $PSScriptRoot -ChildPath 'runtime.local.json'
if (!(Test-Path -LiteralPath $bindingPath -PathType Leaf)) {
    throw 'Missing local CDP runtime binding; export or copy this page again with the picker.'
}
$bindingFile = Get-Item -LiteralPath $bindingPath -Force
if ($bindingFile.Length -gt 32768 -or ($bindingFile.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw 'Invalid local CDP runtime binding file.'
}
$rawBinding = Get-Content -LiteralPath $bindingPath -Raw -Encoding UTF8
if (!$rawBinding -or !$rawBinding.TrimStart().StartsWith('{')) { throw 'Invalid local CDP runtime binding.' }
$binding = ConvertFrom-Json -InputObject $rawBinding
if ($binding -isnot [pscustomobject]) { throw 'Invalid local CDP runtime binding.' }
$keys = @($binding.PSObject.Properties.Name)
if ($keys.Count -ne 2 -or $keys -cnotcontains 'schemaVersion' -or $keys -cnotcontains 'command' -or
    ($binding.schemaVersion -isnot [int] -and $binding.schemaVersion -isnot [long]) -or $binding.schemaVersion -ne 1 -or
    $binding.command -isnot [array] -or $binding.command.Count -notin (1, 2) -or
    @($binding.command | Where-Object { $_ -isnot [string] -or [string]::IsNullOrWhiteSpace($_) }).Count -ne 0) {
    throw 'Invalid local CDP runtime binding.'
}

$program = Get-AbsoluteFilePath -Path $binding.command[0] -Extension '.exe' -Existing
$programArguments = @()
if ($binding.command.Count -eq 2) {
    $app = Get-AbsoluteFilePath -Path $binding.command[1] -Extension '.py' -Existing
    if ([IO.Path]::GetFileName($program) -notin ('python.exe', 'pythonw.exe') -or [IO.Path]::GetFileName($app) -ine 'app.py') {
        throw 'A two-part runtime binding must identify Python and app.py.'
    }
    $programArguments += $app
}
$programArguments += @('--cdp-task', $request, '--output', $result)
# A pipeline waits for a windowed executable as well as a console program.
& $program @programArguments | Out-Host
exit $LASTEXITCODE
