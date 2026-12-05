param(
    [ValidateSet('move','click','dblclick','rdclick','wheel')][string]$Action = 'click',
    [int]$X = 0,
    [int]$Y = 0,
    [int]$Wheel = -120
)
Add-Type -AssemblyName System.Windows.Forms
Add-Type -Namespace '' -Name 'Me3' -MemberDefinition @'
[DllImport("user32.dll", SetLastError=true)] public static extern void mouse_event(uint f, uint dx, uint dy, uint data, System.UIntPtr extra);
[DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT p);
[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
[StructLayout(LayoutKind.Sequential)] public struct POINT { public int X; public int Y; }
'@
[void][Me3]::SetProcessDPIAware()
$b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$W = $b.Width; $H = $b.Height
$nx = [uint32]([math]::Round($X * 65535 / ($W - 1)))
$ny = [uint32]([math]::Round($Y * 65535 / ($H - 1)))
$MOVE_ABS = 0x8001
$DOWN_L = 0x0002; $UP_L = 0x0004
$DOWN_R = 0x0008; $UP_R = 0x0010

[Me3]::mouse_event($MOVE_ABS, $nx, $ny, 0, [System.UIntPtr]::Zero)
Start-Sleep -Milliseconds 120
switch ($Action) {
    'move' { }
    'click' {
        [Me3]::mouse_event($DOWN_L, 0, 0, 0, [System.UIntPtr]::Zero)
        Start-Sleep -Milliseconds 50
        [Me3]::mouse_event($UP_L, 0, 0, 0, [System.UIntPtr]::Zero)
    }
    'rdclick' {
        [Me3]::mouse_event($DOWN_R, 0, 0, 0, [System.UIntPtr]::Zero)
        Start-Sleep -Milliseconds 50
        [Me3]::mouse_event($UP_R, 0, 0, 0, [System.UIntPtr]::Zero)
    }
    'dblclick' {
        foreach ($n in 1..2) {
            [Me3]::mouse_event($DOWN_L, 0, 0, 0, [System.UIntPtr]::Zero)
            Start-Sleep -Milliseconds 40
            [Me3]::mouse_event($UP_L, 0, 0, 0, [System.UIntPtr]::Zero)
            Start-Sleep -Milliseconds 60
        }
    }
    'wheel' {
        $d = [uint32]([int64]$Wheel -band 0xFFFFFFFF)
        [Me3]::mouse_event(0x0800, 0, 0, $d, [System.UIntPtr]::Zero)
    }
}
$p = New-Object Me3+POINT
[void][Me3]::GetCursorPos([ref]$p)
"$Action at $X,$Y -> cursor $($p.X),$($p.Y) screen=$($W)x$($H)"
