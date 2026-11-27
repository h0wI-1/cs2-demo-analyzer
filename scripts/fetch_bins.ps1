# Скачивает бинарники, которые упаковываются в приложение.
# Запуск (из корня репозитория):  pwsh scripts/fetch_bins.ps1
# Версии можно переопределить параметрами или переменными окружения.
param(
    [string]$LlamaTag = $(if ($env:LLAMA_CPP_TAG) { $env:LLAMA_CPP_TAG } else { "b6700" }),
    [string]$CsgoveTag = $(if ($env:CSGOVE_TAG) { $env:CSGOVE_TAG } else { "v1.0.0" }),
    [string]$CudaVer = $(if ($env:LLAMA_CUDA_VER) { $env:LLAMA_CUDA_VER } else { "12.4" })
)
$ErrorActionPreference = "Stop"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..")
$Bin = Join-Path $Root "src/cs2coach/resources/bin"
$Tmp = Join-Path $Root "build/_dl"
New-Item -ItemType Directory -Force $Bin, $Tmp | Out-Null

function Get-Release($repo, $tag, $pattern, $dest) {
    Write-Host "==> $repo $tag  [$pattern]"
    gh release download $tag --repo $repo --pattern $pattern --dir $dest --clobber
    if ($LASTEXITCODE -ne 0) { throw "gh release download failed: $repo $tag $pattern" }
}

# --- llama.cpp: CUDA (+cudart) и Vulkan сборки ---
$dl = Join-Path $Tmp "llama"
New-Item -ItemType Directory -Force $dl | Out-Null
Get-Release "ggml-org/llama.cpp" $LlamaTag "llama-*-bin-win-cuda-$CudaVer-x64.zip" $dl
Get-Release "ggml-org/llama.cpp" $LlamaTag "cudart-llama-bin-win-cuda-$CudaVer-x64.zip" $dl
Get-Release "ggml-org/llama.cpp" $LlamaTag "llama-*-bin-win-vulkan-x64.zip" $dl

$cuda = Join-Path $Bin "llama-cuda"
$vulkan = Join-Path $Bin "llama-vulkan"
Remove-Item -Recurse -Force $cuda, $vulkan -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $cuda, $vulkan | Out-Null
Get-ChildItem $dl -Filter "*cuda*.zip" | ForEach-Object { Expand-Archive $_.FullName -DestinationPath $cuda -Force }
Get-ChildItem $dl -Filter "*vulkan*.zip" | ForEach-Object { Expand-Archive $_.FullName -DestinationPath $vulkan -Force }

# --- akiver/CS-Demo-Voice-Extractor (csgove.exe, MIT) ---
$dl2 = Join-Path $Tmp "csgove"
New-Item -ItemType Directory -Force $dl2 | Out-Null
Get-Release "akiver/csgo-voice-extractor" $CsgoveTag "*windows*" $dl2
$exe = Get-ChildItem $dl2 -Recurse -Filter "*.exe" | Select-Object -First 1
if (-not $exe) {
    $zip = Get-ChildItem $dl2 -Filter "*.zip" | Select-Object -First 1
    if ($zip) { Expand-Archive $zip.FullName -DestinationPath $dl2 -Force }
    $exe = Get-ChildItem $dl2 -Recurse -Filter "*.exe" | Select-Object -First 1
}
if (-not $exe) { throw "csgove.exe not found in release $CsgoveTag" }
Copy-Item $exe.FullName (Join-Path $Bin "csgove.exe") -Force

Write-Host "Done:"
Get-ChildItem $Bin -Recurse -File | Select-Object -First 15 FullName
