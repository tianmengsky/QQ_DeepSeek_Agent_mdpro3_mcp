param(
    [int[]]$Ys = @(60, 120, 180),
    [int]$X = 286,
    [string]$Out = (Join-Path (Resolve-Path "$PSScriptRoot\..").Path 'logs\probe.png'),
    [int]$CropX = 200, [int]$CropY = 150, [int]$CropW = 900, [int]$CropH = 700
)
Add-Type -AssemblyName System.Drawing, System.Windows.Forms
Add-Type -Namespace '' -Name 'Wp3' -MemberDefinition @'
[DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, uint data, System.UIntPtr extra);
[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
'@
[void][Wp3]::SetProcessDPIAware()
$b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$W = $b.Width; $H = $b.Height
$strips = @()
foreach ($y in $Ys) {
    $nx = [uint32]([math]::Round($X * 65535 / ($W - 1)))
    $ny = [uint32]([math]::Round($y * 65535 / ($H - 1)))
    [Wp3]::mouse_event(0x8001, $nx, $ny, 0, [System.UIntPtr]::Zero)
    Start-Sleep -Milliseconds 550
    $bmp = New-Object System.Drawing.Bitmap($W, $H)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.CopyFromScreen(0, 0, 0, 0, $bmp.Size)
    $g.Dispose()
    $crop = New-Object System.Drawing.Bitmap($CropW, $CropH)
    $gc = [System.Drawing.Graphics]::FromImage($crop)
    $gc.DrawImage($bmp, (New-Object System.Drawing.Rectangle(0, 0, $CropW, $CropH)), (New-Object System.Drawing.Rectangle($CropX, $CropY, $CropW, $CropH)), [System.Drawing.GraphicsUnit]::Pixel)
    $gc.DrawString("X=$X Y=$y", (New-Object System.Drawing.Font('Consolas', 24)), [System.Drawing.Brushes]::Yellow, 8, 8)
    $gc.Dispose()
    $strips += $crop
    $bmp.Dispose()
}
$total = New-Object System.Drawing.Bitmap($CropW, ($CropH * $strips.Count))
$gt = [System.Drawing.Graphics]::FromImage($total)
for ($i = 0; $i -lt $strips.Count; $i++) { $gt.DrawImage($strips[$i], 0, ($CropH * $i)) }
$gt.Dispose()
$total.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
"$Out $($total.Width)x$($total.Height) screen=$W x $H"
$total.Dispose()
