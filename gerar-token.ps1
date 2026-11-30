# Gera o Refresh Token do Zoho a partir do código da tela "Generate Code"
# e grava no .env. Uso:  powershell -ExecutionPolicy Bypass -File .\gerar-token.ps1

$ErrorActionPreference = "Stop"
$envFile = Join-Path $PSScriptRoot ".env"
if (-not (Test-Path $envFile)) { Write-Host "Arquivo .env não encontrado. Copie .env.example para .env e preencha ZOHO_CLIENT_ID e ZOHO_CLIENT_SECRET." -ForegroundColor Red; exit 1 }

$linhas = Get-Content $envFile -Encoding UTF8
$cfg = @{}
foreach ($l in $linhas) { if ($l -match '^([A-Z_]+)=(.*)$') { $cfg[$Matches[1]] = $Matches[2].Trim() } }
foreach ($k in "ZOHO_CLIENT_ID", "ZOHO_CLIENT_SECRET") {
    if (-not $cfg[$k]) { Write-Host "$k está vazio no .env. Preencha antes de continuar." -ForegroundColor Red; exit 1 }
}
$accounts = if ($cfg["ZOHO_ACCOUNTS_URL"]) { $cfg["ZOHO_ACCOUNTS_URL"] } else { "https://accounts.zoho.com" }

Write-Host ""
Write-Host "Cole o código gerado na aba 'Generate Code' do api-console.zoho.com e aperte Enter:" -ForegroundColor Cyan
$code = (Read-Host).Trim().Trim('"').Trim("'")

try {
    $r = Invoke-RestMethod -Method Post "$accounts/oauth/v2/token" -Body @{
        grant_type = "authorization_code"; client_id = $cfg["ZOHO_CLIENT_ID"]
        client_secret = $cfg["ZOHO_CLIENT_SECRET"]; code = $code }
} catch { Write-Host "Falha ao falar com o Zoho: $($_.Exception.Message)" -ForegroundColor Red; exit 1 }

if ($r.error) {
    $dica = switch ($r.error) {
        "invalid_code"   { "O código expirou (vale 10 min) ou já foi usado. Gere outro e rode o script de novo." }
        "invalid_client" { "Client ID ou Client Secret do .env não batem com o Self Client." }
        default          { "Confira a seção 'Usar com um Zoho Desk de verdade' do README." }
    }
    Write-Host "Erro do Zoho: $($r.error). $dica" -ForegroundColor Red; exit 1
}
if (-not $r.refresh_token) {
    Write-Host "O Zoho não devolveu refresh_token. Gere um código NOVO (não reutilize) e rode de novo." -ForegroundColor Red; exit 1
}

$novas = $linhas | ForEach-Object { if ($_ -match '^ZOHO_REFRESH_TOKEN=') { "ZOHO_REFRESH_TOKEN=$($r.refresh_token)" } else { $_ } }
if (-not ($linhas -match '^ZOHO_REFRESH_TOKEN=')) { $novas += "ZOHO_REFRESH_TOKEN=$($r.refresh_token)" }
[System.IO.File]::WriteAllLines($envFile, [string[]]$novas, (New-Object System.Text.UTF8Encoding $false))
Write-Host "Refresh Token gravado no .env. Escopos autorizados: $($r.scope)" -ForegroundColor Green

Write-Host "Reiniciando o sync..." -ForegroundColor Cyan
Push-Location $PSScriptRoot
docker compose up -d
Pop-Location
Write-Host ""
Write-Host "Pronto. Acompanhe a carga com:  docker compose logs -f sync" -ForegroundColor Green
