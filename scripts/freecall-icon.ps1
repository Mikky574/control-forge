# Draw the native vector mark at each Windows icon size.
param([Parameter(Mandatory=$true)][string]$OutputPath)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName PresentationCore, WindowsBase
$sizes = @(16,24,32,48,64,128,256)
$images = [System.Collections.Generic.List[byte[]]]::new()
$brush = [System.Windows.Media.BrushConverter]::new()
foreach ($n in $sizes) {
    $visual = [System.Windows.Media.DrawingVisual]::new()
    $dc = $visual.RenderOpen()
    $dc.PushTransform([System.Windows.Media.ScaleTransform]::new($n/50,$n/50))
    $dc.DrawEllipse($brush.ConvertFromString("#11212A"),$null,[Windows.Point]::new(25,25),25,25)
    $dc.DrawGeometry($brush.ConvertFromString("#EFFFFA"),$null,[Windows.Media.Geometry]::Parse("M13 35L20 14Q20.6 12 23 12L39 12L33 18L25 18L19 35Z"))
    $dc.DrawGeometry($brush.ConvertFromString("#6CE8C4"),$null,[Windows.Media.Geometry]::Parse("M24 22L34 22L28 28L22 28Z"))
    $dc.Pop()
    $dc.Close()
    $bitmap = [Windows.Media.Imaging.RenderTargetBitmap]::new($n,$n,96,96,[Windows.Media.PixelFormats]::Pbgra32)
    $bitmap.Render($visual)
    $encoder = [Windows.Media.Imaging.PngBitmapEncoder]::new()
    $encoder.Frames.Add([Windows.Media.Imaging.BitmapFrame]::Create($bitmap))
    $memory = [IO.MemoryStream]::new()
    $encoder.Save($memory)
    $images.Add($memory.ToArray())
    $memory.Dispose()
}
$file = [IO.BinaryWriter]::new([IO.File]::Create($OutputPath))
try {
    $file.Write([UInt16]0)
    $file.Write([UInt16]1)
    $file.Write([UInt16]$sizes.Count)
    $offset = 6 + 16 * $sizes.Count
    for ($i=0; $i -lt $sizes.Count; $i++) {
        $file.Write([byte]($sizes[$i] % 256))
        $file.Write([byte]($sizes[$i] % 256))
        $file.Write([UInt16]0)
        $file.Write([UInt16]1)
        $file.Write([UInt16]32)
        $file.Write([int]$images[$i].Length)
        $file.Write([int]$offset)
        $offset += $images[$i].Length
    }
    foreach ($png in $images) { $file.Write($png) }
} finally { $file.Dispose() }
