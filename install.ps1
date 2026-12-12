# Install Freehand for Windows with uv, which also provides the Python it runs on.
#
#   powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/microsoft/FreeHand/main/install.ps1 | iex"
#
# Freehand runs the model's commands in bash, so it needs Git for Windows (which brings bash); this script installs
# it with winget when it is missing. FREEHAND_INSTALL_SPEC picks something else to install than the GitHub source, for
# example a local checkout. Run it again, or `freehand update`, to upgrade.
$ErrorActionPreference = "Stop"
$spec = if ($env:FREEHAND_INSTALL_SPEC) { $env:FREEHAND_INSTALL_SPEC } else { "git+https://github.com/microsoft/FreeHand" }

function Have($name) { [bool](Get-Command $name -ErrorAction SilentlyContinue) }

if (-not (Have git)) {
    if (Have winget) {
        Write-Host "Installing Git for Windows, which provides the bash Freehand runs commands in..."
        winget install --id Git.Git --source winget --accept-source-agreements --accept-package-agreements
    } else {
        Write-Host "warning: Git for Windows is not installed; Freehand needs its bash. Install it from https://git-scm.com/download/win" -ForegroundColor Yellow
    }
}

if (-not (Have uv)) {
    Write-Host "Installing uv (https://docs.astral.sh/uv/), which manages Freehand's Python environment..."
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

uv tool install --upgrade --python 3.12 $spec

$bin = (& uv tool dir --bin 2>$null | Out-String).Trim()
if (-not $bin) { $bin = "$env:USERPROFILE\.local\bin" }
$onPath = ($env:Path -split ';') -contains $bin

Write-Host ""
Write-Host "Freehand is installed. Next:"
if (-not $onPath) {
    # uv adds its directory to the user PATH, which only new processes read
    Write-Host "  `$env:Path = `"$bin;`$env:Path`"     # or open a new terminal: $bin is not on this shell's PATH yet"
}
Write-Host "  freehand login      # Continue with ChatGPT (or an API key: freehand login openai | anthropic)"
Write-Host "  cd your\project; freehand"
