# Separate local accounts/workspace. Registration does not verify email yet.
param([switch]$AllowBibliography, [switch]$AllowDiscovery, [switch]$AllowChallenges)
$sraRepo = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $sraRepo
try {
    $sraArgs = @('-m', 'tools.serve_local', '--mode', 'accounts', '--port', '8077', '--allow-registration')
    if ($AllowBibliography) { $sraArgs += '--allow-live-bibliography' }
    if ($AllowDiscovery) { $sraArgs += '--allow-live-discovery' }
    if ($AllowChallenges) { $sraArgs += '--allow-live-challenges' }
    & (Join-Path $sraRepo 'venv\Scripts\python.exe') @sraArgs
} finally {
    Pop-Location
}
