# Open the installed Scientific Imaging documentation through the managed dispatcher.
$dispatcher = Join-Path $PSScriptRoot 'spi.ps1'
& $dispatcher run spi-docs @args
exit $LASTEXITCODE
