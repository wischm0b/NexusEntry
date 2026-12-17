$ErrorActionPreference = 'Stop'
$taskSource = Join-Path $PSScriptRoot '../outputs/call-auth-fix'
$androidRoot = Join-Path $env:USERPROFILE "Documents/ioBroker/jarvis-push-android"
$javaRoot = Join-Path $androidRoot 'app/src/main/java/de/jarvispush/app'
$activity = Join-Path $javaRoot 'DoorbellCallActivity.java'
$gradlePath = Join-Path $androidRoot 'app/build.gradle'
$gradleText = [IO.File]::ReadAllText($gradlePath)
if ([IO.File]::ReadAllText($activity).Contains('private AccountWebGateway callGateway;')) {
    throw 'Android source changed; refusing to overwrite concurrent work.'
}
$backup = Join-Path $androidRoot ('call-auth-backup-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $backup | Out-Null
Copy-Item -LiteralPath $activity -Destination $backup
Copy-Item -LiteralPath $gradlePath -Destination $backup
Copy-Item -LiteralPath (Join-Path $androidRoot 'app/src/main/assets/doorbell-talk.html') -Destination $backup
Copy-Item -LiteralPath (Join-Path $taskSource 'DoorbellCallActivity.java') -Destination $activity
Copy-Item -LiteralPath (Join-Path $taskSource 'NexusCallEndpoint.java') -Destination $javaRoot
Copy-Item -LiteralPath (Join-Path $taskSource 'NexusCallEndpointTest.java') -Destination (Join-Path $androidRoot 'app/src/test/java/de/jarvispush/app')
Copy-Item -LiteralPath (Join-Path $taskSource 'doorbell-talk.html') -Destination (Join-Path $androidRoot 'app/src/main/assets/doorbell-talk.html')
Write-Output "Call authentication fix installed; app version preserved; backup: $backup"
