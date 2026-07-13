# Path to your input file (list of paths, one per line)
$inputFile  = "C:\Users\LeonardoAlvesdeOlive\Hy Brazil Energia S.A\EvalUAUFiles\filelist.txt"

# Path to the output file (only existing paths will be written here)
$outputFile = "C:\Users\LeonardoAlvesdeOlive\Hy Brazil Energia S.A\EvalUAUFiles\valid_filelist.txt"

# Read all lines, trim whitespace, skip blank lines
$paths = Get-Content -Path $inputFile | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne "" }

# Filter to only paths that exist
$existingPaths = $paths | Where-Object { Test-Path -LiteralPath $_ }

# Write results to the output file
$existingPaths | Set-Content -Path $outputFile

Write-Host "Checked $($paths.Count) paths. Found $($existingPaths.Count) existing files."
Write-Host "Results saved to $outputFile"