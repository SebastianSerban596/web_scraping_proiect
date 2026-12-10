$ProjectDir = "C:\Users\seb\Desktop\proiect_web-scraping\web_scraping_proiect"
$PythonExe  = "C:\Users\seb\AppData\Local\Programs\Python\Python315\python.exe"
$LogFile    = Join-Path $ProjectDir "output\hourly_scrape.log"

Set-Location $ProjectDir
New-Item -ItemType Directory -Force -Path (Join-Path $ProjectDir "output") | Out-Null

# Add 0 to 300 seconds (0-5 min) of random jitter -> 60-65 min effective interval
$JitterSeconds = Get-Random -Minimum 0 -Maximum 301
Start-Sleep -Seconds $JitterSeconds

$StartStamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
Add-Content -Path $LogFile -Value "[$StartStamp] Starting hourly scrape (jitter: ${JitterSeconds}s)..."

& $PythonExe main.py scrape --sites emag altex evomag forit --delay 2.5 --quiet *>> $LogFile

$EndStamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
Add-Content -Path $LogFile -Value "[$EndStamp] Finished hourly scrape (exit code: $LASTEXITCODE).`r`n"