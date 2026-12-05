param(
    [string]$HostAddr = '127.0.0.1',
    [int]$Port = 7911,
    [string]$Password = '',
    [string]$Name = 'DSH',
    [string]$Deck = 'AI_BlueEyes',
    [string]$Version = '0x1362',
    [int]$WaitSeconds = 12
)
$root = (Resolve-Path "$PSScriptRoot\..").Path
New-Item -ItemType Directory -Path (Join-Path $root 'logs') -Force | Out-Null
$exe = Join-Path $root 'out\windbot\WindBot.exe'
$logOut = Join-Path $root 'logs\join.out'
$logErr = Join-Path $root 'logs\join.err'
Remove-Item $logOut, $logErr -ErrorAction SilentlyContinue
$args = @("Name=$Name", "Host=$HostAddr", "Port=$Port", "Deck=$Deck", "Version=$Version")
if ($Password) { $args += "HostInfo=$Password" }
"launching: WindBot.exe " + ($args -join ' ')
$p = Start-Process -FilePath $exe -ArgumentList $args -WorkingDirectory (Split-Path $exe) -PassThru `
    -RedirectStandardOutput $logOut -RedirectStandardError $logErr -WindowStyle Hidden
Start-Sleep -Seconds $WaitSeconds
$alive = -not $p.HasExited
"process alive: $alive"
"--- stdout ---"
Get-Content $logOut -ErrorAction SilentlyContinue
"--- stderr ---"
Get-Content $logErr -ErrorAction SilentlyContinue | Select-Object -First 15
"--- conns to ${Port} ---"
Get-NetTCPConnection -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -eq $Port -or $_.RemotePort -eq $Port } |
    Select-Object State, LocalAddress, LocalPort, RemoteAddress, RemotePort, OwningProcess | Format-Table -AutoSize
