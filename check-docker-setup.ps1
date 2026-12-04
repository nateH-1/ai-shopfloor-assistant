# Validate the Windows Docker setup without changing files or starting services.
$problems = [System.Collections.Generic.List[string]]::new()

Push-Location -LiteralPath $PSScriptRoot
try {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-Host 'Install Docker Desktop before running the setup check.'
        exit 1
    }

    docker info --format '{{.ServerVersion}}' 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        $problems.Add('Start Docker Desktop and run this check from a terminal with access to its engine.')
    }

    if (-not (Test-Path -LiteralPath '.env' -PathType Leaf)) {
        $problems.Add('Create a root .env from backend/.env.example and set FLASK_SECRET_KEY.')
    }
    else {
        # Inspect the effective Compose settings without printing environment values.
        $config = docker compose config --format json 2>$null
        if ($LASTEXITCODE -ne 0) {
            $problems.Add('Compose configuration did not resolve. Run docker compose config --quiet for details.')
        }
        else {
            $settings = ($config -join [Environment]::NewLine | ConvertFrom-Json -ErrorAction Stop).services.backend.environment
            if ([string]::IsNullOrWhiteSpace($settings.FLASK_SECRET_KEY) -or
                $settings.FLASK_SECRET_KEY -eq 'change-me-in-production') {
                $problems.Add('Set a stable, private FLASK_SECRET_KEY in the root .env.')
            }

            try {
                $baseUrl = [uri]$settings.OLLAMA_BASE_URL
                if (-not $baseUrl.IsAbsoluteUri -or $baseUrl.Scheme -notin @('http', 'https')) {
                    throw 'Expected an HTTP(S) Ollama URL.'
                }
                if ($baseUrl.IsLoopback) {
                    $problems.Add('OLLAMA_BASE_URL points to the backend container itself. For host Ollama, use http://host.docker.internal:11434.')
                }
                else {
                    $hostUrl = $baseUrl.AbsoluteUri.TrimEnd('/')
                    if ($baseUrl.Host -eq 'host.docker.internal') {
                        $hostUrl = $hostUrl -replace '://host\.docker\.internal(?=[:/]|$)', '://localhost'
                    }
                    $installed = (Invoke-RestMethod -Uri "$hostUrl/api/tags" -TimeoutSec 5).models.name
                    $required = @($settings.OLLAMA_MODEL, $settings.OLLAMA_EMBEDDING_MODEL) | Select-Object -Unique
                    foreach ($model in $required) {
                        if ($installed -cnotcontains $model -and $installed -cnotcontains "$($model):latest") {
                            $problems.Add("Ollama model '$model' is missing. Run ollama pull $model on the Ollama host.")
                        }
                    }
                }
            }
            catch {
                $problems.Add('Ollama did not return its model list. Start Ollama and check OLLAMA_BASE_URL.')
            }
        }
    }

    foreach ($folder in @('chroma_db', 'knowledge_base', 'backend/users_database')) {
        if (-not (Test-Path -LiteralPath $folder -PathType Container)) {
            $problems.Add("Required data folder '$folder' is missing. Restore it or create it for a fresh installation.")
        }
    }

    foreach ($file in @('model.bin', 'config.json', 'tokenizer.json')) {
        if (-not (Test-Path -LiteralPath ".models/whisper-base.en/$file" -PathType Leaf)) {
            Write-Warning 'Whisper model files are incomplete. Chat remains available. See docs/LOCAL_SPEECH.md to enable microphone transcription.'
            break
        }
    }

    if ($problems.Count) {
        foreach ($problem in $problems) {
            Write-Host "FAIL: $problem"
        }
        exit 1
    }

    Write-Host 'Setup checks passed. Run docker compose up --build, then check backend readiness.'
}
finally {
    Pop-Location
}
