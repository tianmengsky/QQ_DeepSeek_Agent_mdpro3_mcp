param(
    [string]$Out = (Join-Path (Resolve-Path "$PSScriptRoot\..").Path 'logs\shot.png'),
    [int]$MaxWidth = 1280
)
Add-Type -AssemblyName System.Drawing, System.Windows.Forms
Add-Type -Namespace '' -Name 'DpiAware' -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
'@
[void][DpiAware]::SetProcessDPIAware()
$b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$bmp = New-Object System.Drawing.Bitmap($b.Width, $b.Height)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($b.X, $b.Y, 0, 0, $bmp.Size)
$g.Dispose()
if ($bmp.Width -gt $MaxWidth) {
    $h = [int]($bmp.Height * $MaxWidth / $bmp.Width)
    $small = New-Object System.Drawing.Bitmap($MaxWidth, $h)
    $gs = [System.Drawing.Graphics]::FromImage($small)
    $gs.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    $gs.DrawImage($bmp, 0, 0, $MaxWidth, $h)
    $gs.Dispose()
    $small.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
    "$Out $($small.Width)x$($small.Height) screen=$($b.Width)x$($b.Height) scale=$([math]::Round($MaxWidth / $b.Width, 4))"
    $small.Dispose()
} else {
    $bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
    "$Out $($bmp.Width)x$($bmp.Height) screen=$($b.Width)x$($b.Height)"
}
$bmp.Dispose()
