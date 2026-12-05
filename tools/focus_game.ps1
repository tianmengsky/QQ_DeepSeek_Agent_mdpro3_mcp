param([ValidateSet('hide','restore')][string]$Mode = 'hide')
$ErrorActionPreference = 'Stop'
Add-Type -Namespace '' -Name 'Wp' -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr a, int x, int y, int cx, int cy, uint f);
[DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
[DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
[StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
'@
$logDir = Join-Path (Resolve-Path "$PSScriptRoot\..").Path 'logs'
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
$statePath = Join-Path $logDir 'window_state.json'
$SWP_NOSIZE = 0x0001
$SWP_NOZORDER = 0x0004
$SWP_NOACTIVATE = 0x0010

if ($Mode -eq 'hide') {
    $keep = @('MDPro3')
    $items = @()
    foreach ($p in Get-Process | Where-Object { $_.MainWindowHandle -ne 0 -and $_.ProcessName -notin $keep }) {
        $r = New-Object Wp+RECT
        [void][Wp]::GetWindowRect($p.MainWindowHandle, [ref]$r)
        if ($r.Left -lt -2000) { continue }   # already parked
        $items += [pscustomobject]@{ Id=$p.Id; Name=$p.ProcessName; Title=$p.MainWindowTitle; X=$r.Left; Y=$r.Top; W=($r.Right-$r.Left); H=($r.Bottom-$r.Top) }
        [void][Wp]::SetWindowPos($p.MainWindowHandle, [IntPtr]::Zero, -4000, -4000, 0, 0, $SWP_NOSIZE -bor $SWP_NOZORDER -bor $SWP_NOACTIVATE)
    }
    $items | ConvertTo-Json -Depth 3 | Set-Content -Encoding UTF8 $statePath
    "parked $($items.Count) windows"
    $items | Select-Object Id,Name,Title | Format-Table -AutoSize
}
else {
    $items = Get-Content $statePath -Raw | ConvertFrom-Json
    foreach ($it in $items) {
        $p = Get-Process -Id $it.Id -ErrorAction SilentlyContinue
        if ($p -and $p.MainWindowHandle -ne 0) {
            [void][Wp]::SetWindowPos($p.MainWindowHandle, [IntPtr]::Zero, $it.X, $it.Y, $it.W, $it.H, 0x0040)
        }
    }
    "restored $($items.Count) windows"
}
