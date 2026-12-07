# Сборка YT Загрузчика под Windows: exe + папка bin (yt-dlp, ffmpeg, deno) -> YTLoader.zip
$ErrorActionPreference = "Stop"
$py = if (Test-Path "$PSScriptRoot\python\python.exe") { "$PSScriptRoot\python\python.exe" } else { "python" }
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Set-Location $PSScriptRoot

$out = Join-Path $PSScriptRoot "release\YTLoader"
$bin = Join-Path $out "bin"
$tmp = Join-Path $PSScriptRoot "tmp"
Remove-Item -Recurse -Force $out, $tmp -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $bin, $tmp | Out-Null

& $py -m pip install --quiet --upgrade pyinstaller pillow
& $py -c "from PIL import Image, ImageDraw; im=Image.new('RGBA',(256,256),(0,0,0,0)); d=ImageDraw.Draw(im); d.rounded_rectangle((8,40,248,216),48,fill=(220,30,40)); d.polygon([(100,84),(100,172),(176,128)],fill='white'); d.rectangle((60,224,196,240),fill=(220,30,40)); im.save('app.ico',sizes=[(16,16),(32,32),(48,48),(256,256)])"
& $py -m PyInstaller --noconfirm --clean --onefile --windowed --name YTLoader --icon app.ico --add-data "app.ico;." ytloader.py
Copy-Item dist\YTLoader.exe $out

Invoke-WebRequest "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe" -OutFile "$bin\yt-dlp.exe"

Invoke-WebRequest "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip" -OutFile "$tmp\ffmpeg.zip"
Expand-Archive "$tmp\ffmpeg.zip" "$tmp\ffmpeg"
Get-ChildItem "$tmp\ffmpeg" -Recurse -Include ffmpeg.exe, ffprobe.exe | Copy-Item -Destination $bin

Invoke-WebRequest "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip" -OutFile "$tmp\deno.zip"
Expand-Archive "$tmp\deno.zip" $bin

Remove-Item -Recurse -Force $tmp
Compress-Archive -Force "$out" (Join-Path $PSScriptRoot "release\YTLoader.zip")
Get-ChildItem -Recurse "$PSScriptRoot\release" | Select-Object FullName, Length
