param(
    [string]$Action = 'list',
    [string]$Title = '',
    [int]$X = 0,
    [int]$Y = 0,
    [string]$Text = '',
    [string]$Keys = ''
)
Add-Type -AssemblyName System.Windows.Forms
if (-not ('Win32Ui' -as [type])) {
Add-Type -Namespace '' -Name 'Win32Ui' -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
[DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
[DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
[DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, System.UIntPtr e);
[DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
[DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
[DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, System.UIntPtr extra);
[StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
'@
}
function Get-Wins {
    Get-Process | Where-Object { $_.MainWindowHandle -ne 0 } | ForEach-Object {
        $r = New-Object Win32Ui+RECT
        [void][Win32Ui]::GetWindowRect($_.MainWindowHandle, [ref]$r)
        [pscustomobject]@{ Id=$_.Id; Title=$_.MainWindowTitle; X=$r.Left; Y=$r.Top; W=($r.Right-$r.Left); H=($r.Bottom-$r.Top) }
    }
}
switch ($Action) {
    'list' { Get-Wins | Format-Table -AutoSize }
    'min'  { Get-Process | Where-Object { $_.MainWindowTitle -like "*$Title*" -and $_.MainWindowHandle -ne 0 } | ForEach-Object { [void][Win32Ui]::ShowWindow($_.MainWindowHandle, 6); "minimized $($_.ProcessName) $($_.Id)" } }
    'max'  { Get-Process | Where-Object { $_.MainWindowTitle -like "*$Title*" -and $_.MainWindowHandle -ne 0 } | ForEach-Object { [void][Win32Ui]::ShowWindow($_.MainWindowHandle, 3); [void][Win32Ui]::SetForegroundWindow($_.MainWindowHandle); "maximized $($_.ProcessName) $($_.Id)" } }
    'focus'{ Get-Process | Where-Object { $_.MainWindowTitle -like "*$Title*" -and $_.MainWindowHandle -ne 0 } | ForEach-Object { [void][Win32Ui]::ShowWindow($_.MainWindowHandle, 9); [void][Win32Ui]::SetForegroundWindow($_.MainWindowHandle); "focused $($_.ProcessName) $($_.Id)" } }
    'click'{
        [void][Win32Ui]::SetCursorPos($X, $Y); Start-Sleep -Milliseconds 120
        [Win32Ui]::mouse_event(0x0002, 0, 0, 0, [System.UIntPtr]::Zero); Start-Sleep -Milliseconds 60
        [Win32Ui]::mouse_event(0x0004, 0, 0, 0, [System.UIntPtr]::Zero); "clicked $X,$Y"
    }
    'top'  {
        Get-Process | Where-Object { $_.MainWindowTitle -like "*$Title*" -and $_.MainWindowHandle -ne 0 } | ForEach-Object {
            $h = $_.MainWindowHandle
            [Win32Ui]::keybd_event(0x12, 0, 0, [System.UIntPtr]::Zero)
            [void][Win32Ui]::SetForegroundWindow($h)
            [Win32Ui]::keybd_event(0x12, 0, 2, [System.UIntPtr]::Zero)
            # HWND_TOPMOST = -1, SWP_NOMOVE|SWP_NOSIZE|SWP_SHOWWINDOW = 0x0043
            [void][Win32Ui]::SetWindowPos($h, [IntPtr](-1), 0, 0, 0, 0, 0x0043)
            "topped $($_.ProcessName) $($_.Id)"
        }
    }
    'untop'{
        Get-Process | Where-Object { $_.MainWindowTitle -like "*$Title*" -and $_.MainWindowHandle -ne 0 } | ForEach-Object {
            [void][Win32Ui]::SetWindowPos($_.MainWindowHandle, [IntPtr](-2), 0, 0, 0, 0, 0x0043)
            "untopped $($_.ProcessName) $($_.Id)"
        }
    }
    'move' { [void][Win32Ui]::SetCursorPos($X, $Y); "moved $X,$Y" }
    'keys' { [System.Windows.Forms.SendKeys]::SendWait($Keys); "sent keys [$Keys]" }
    'type' { [System.Windows.Forms.SendKeys]::SendWait($Text); "typed" }
}
