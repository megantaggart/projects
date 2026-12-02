[CmdletBinding()]
param(
    [string]$PlanPath,
    [switch]$ValidateOnly
)

# Private plans, image files, user-data, logs and receipts must remain on NAS.
# Dot-source this file to test its pure guards without running the writer.

function Get-PiCardField {
    param($Object, [string]$Name)
    $property = $Object.PSObject.Properties[$Name]
    if ($null -eq $property) { throw "Required field missing: $Name" }
    return $property.Value
}

function Assert-PiCardUncPath {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path) -or
        $Path -notmatch '^\\\\[^\\]+\\[^\\]+\\[^\\]') {
        throw 'A complete UNC file path is required.'
    }
    if ($Path.Contains('/') -or $Path -match '[\x00-\x1f:*?"<>|]') {
        throw 'UNC path contains unsupported characters.'
    }
    $segments = $Path.Substring(2).Split('\')
    foreach ($segment in $segments) {
        if ([string]::IsNullOrEmpty($segment) -or $segment -in @('.', '..') -or
            $segment -match '[. ]$' -or
            $segment -match '^(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)') {
            throw 'UNC path contains an unsafe segment.'
        }
    }
    if ($segments[0] -in @('localhost', '127.0.0.1', '::1')) {
        throw 'Local shares are not NAS storage.'
    }
}

function Get-PiCardUncShare {
    param([string]$Path)
    Assert-PiCardUncPath $Path
    $segments = $Path.Substring(2).Split('\')
    return ('\\' + $segments[0] + '\' + $segments[1]).ToLowerInvariant()
}

function Assert-PiCardPlan {
    param($Plan, [string]$PrivatePlanPath)
    Assert-PiCardUncPath $PrivatePlanPath
    $required = @(
        'TargetDiskNumber', 'TargetSizeBytes', 'TargetUniqueId', 'TargetHostName',
        'EraseAuthorized', 'ImagePathUNC', 'CompressedSha256', 'ExtractedSha256',
        'UserDataPathUNC', 'UserDataSha256', 'ImagerPath', 'ExpectedImagerVersion',
        'ReceiptPathUNC', 'StdoutPathUNC', 'StderrPathUNC', 'LogPathUNC'
    )
    foreach ($field in $required) { $null = Get-PiCardField $Plan $field }
    foreach ($property in $Plan.PSObject.Properties.Name) {
        if ($property -notin $required) { throw 'Unknown plan field.' }
    }
    if ($Plan.EraseAuthorized -isnot [bool] -or $Plan.EraseAuthorized -ne $true) {
        throw 'Explicit erase authorisation is required.'
    }
    if (($Plan.TargetDiskNumber -isnot [int] -and $Plan.TargetDiskNumber -isnot [long]) -or
        $Plan.TargetDiskNumber -lt 0 -or $Plan.TargetDiskNumber -gt 255) {
        throw 'Invalid physical disk number.'
    }
    if (($Plan.TargetSizeBytes -isnot [int] -and $Plan.TargetSizeBytes -isnot [long]) -or
        $Plan.TargetSizeBytes -lt 16000000000 -or $Plan.TargetSizeBytes -gt 256000000000) {
        throw 'Card size must be within the accepted 16 to 256 GB range.'
    }
    if ($Plan.TargetUniqueId -isnot [string] -or
        [string]::IsNullOrWhiteSpace($Plan.TargetUniqueId) -or
        $Plan.TargetUniqueId -match '[\x00-\x1f]') {
        throw 'A nonempty exact disk identity is required.'
    }
    if ($Plan.TargetHostName -cnotin @('k3s-cp-02', 'k3s-cp-03')) {
        throw 'Hostname is outside the approved Pi pair.'
    }
    foreach ($field in @('CompressedSha256', 'ExtractedSha256', 'UserDataSha256')) {
        if ($Plan.$field -isnot [string] -or $Plan.$field -notmatch '^[0-9a-fA-F]{64}$') {
            throw 'Invalid SHA256 value.'
        }
    }
    if ($Plan.ImagerPath -cne 'C:\Program Files\Raspberry Pi Ltd\Imager\rpi-imager.exe' -or
        $Plan.ExpectedImagerVersion -cne 'v2.0.12') {
        throw 'Imager path or pinned version is not approved.'
    }
    $nasFields = @('ImagePathUNC', 'UserDataPathUNC', 'ReceiptPathUNC',
                   'StdoutPathUNC', 'StderrPathUNC', 'LogPathUNC')
    $share = Get-PiCardUncShare $PrivatePlanPath
    $paths = @($PrivatePlanPath)
    foreach ($field in $nasFields) {
        if ($Plan.$field -isnot [string]) { throw 'NAS file path must be a string.' }
        Assert-PiCardUncPath $Plan.$field
        if ((Get-PiCardUncShare $Plan.$field) -cne $share) {
            throw 'All private inputs and outputs must use the plan NAS share.'
        }
        $paths += $Plan.$field
    }
    if (@($paths | ForEach-Object { $_.ToLowerInvariant() } | Select-Object -Unique).Count -ne $paths.Count) {
        throw 'Plan input and output paths must be distinct.'
    }
    if ($Plan.ImagePathUNC -notmatch '(?i)\.img\.xz$') {
        throw 'The approved image input is a compressed .img.xz file.'
    }
}

function Assert-PiCardDisk {
    param($Disk, $Plan)
    foreach ($field in @('Number', 'Size', 'UniqueId', 'BusType', 'IsBoot', 'IsSystem', 'IsOffline', 'IsReadOnly')) {
        $null = Get-PiCardField $Disk $field
    }
    $integerTypes = @([byte], [sbyte], [int16], [uint16], [int32], [uint32], [int64], [uint64])
    foreach ($field in @('Number', 'Size')) {
        if ($null -eq $Disk.$field -or $Disk.$field.GetType() -notin $integerTypes) {
            throw 'Physical disk number and size must be reported as integers.'
        }
    }
    if ($Disk.UniqueId -isnot [string] -or [string]::IsNullOrWhiteSpace($Disk.UniqueId)) {
        throw 'Physical disk identity is unavailable.'
    }
    if ([int]$Disk.Number -ne [int]$Plan.TargetDiskNumber -or
        [long]$Disk.Size -ne [long]$Plan.TargetSizeBytes -or
        -not [string]::Equals([string]$Disk.UniqueId, $Plan.TargetUniqueId, [StringComparison]::Ordinal) -or
        [string]$Disk.BusType -cne 'USB') {
        throw 'The physical target no longer matches the approved card.'
    }
    foreach ($field in @('IsBoot', 'IsSystem', 'IsOffline', 'IsReadOnly')) {
        if ($Disk.$field -isnot [bool] -or $Disk.$field -ne $false) {
            throw 'System, boot, offline, readonly or indeterminate disks are forbidden.'
        }
    }
}

function New-PiCardImagerArguments {
    param($Plan)
    return @('--cli', '--sha256', $Plan.ExtractedSha256.ToLowerInvariant(),
        '--cloudinit-userdata', $Plan.UserDataPathUNC, '--disable-eject',
        '--log-file', $Plan.LogPathUNC, '--debug', $Plan.ImagePathUNC,
        ('\\.\PhysicalDrive' + $Plan.TargetDiskNumber))
}

function ConvertTo-PiCardWindowsArgument {
    param([AllowEmptyString()][string]$Value)
    # Windows CommandLineToArgvW escaping; quote every argument, including UNC paths.
    $builder = New-Object System.Text.StringBuilder
    $null = $builder.Append('"')
    $slashes = 0
    foreach ($character in $Value.ToCharArray()) {
        if ($character -eq '\') { $slashes++; continue }
        if ($character -eq '"') {
            $null = $builder.Append(('\' * (2 * $slashes + 1)))
            $null = $builder.Append('"')
        } else {
            $null = $builder.Append(('\' * $slashes))
            $null = $builder.Append($character)
        }
        $slashes = 0
    }
    $null = $builder.Append(('\' * (2 * $slashes)))
    $null = $builder.Append('"')
    return $builder.ToString()
}

function Get-PiCardStreamSha256 {
    param([System.IO.Stream]$Stream)
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try {
        $Stream.Position = 0
        $digest = $algorithm.ComputeHash($Stream)
        $Stream.Position = 0
        return ([BitConverter]::ToString($digest)).Replace('-', '').ToLowerInvariant()
    } finally { $algorithm.Dispose() }
}

function Save-PiCardReceipt {
    param([string]$Path, $Receipt)
    Assert-PiCardUncPath $Path
    $temporary = $Path + '.' + [guid]::NewGuid().ToString('N') + '.pending'
    $stream = $null
    try {
        $stream = [IO.File]::Open($temporary, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
        $bytes = (New-Object Text.UTF8Encoding($false)).GetBytes(($Receipt | ConvertTo-Json -Depth 12))
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush($true)
        $stream.Dispose(); $stream = $null
        if ([IO.File]::Exists($Path)) { [IO.File]::Replace($temporary, $Path, $null) }
        else { [IO.File]::Move($temporary, $Path) }
    } finally {
        if ($null -ne $stream) { $stream.Dispose() }
        if ([IO.File]::Exists($temporary)) { [IO.File]::Delete($temporary) }
    }
}

function Test-PiCardNasOutputs {
    param($Plan)
    $parents = @()
    foreach ($field in @('ReceiptPathUNC', 'StdoutPathUNC', 'StderrPathUNC', 'LogPathUNC')) {
        $path = $Plan.$field
        if ([IO.File]::Exists($path) -or [IO.Directory]::Exists($path)) {
            throw 'An output already exists; this plan cannot start another write.'
        }
        $parent = [IO.Path]::GetDirectoryName($path)
        if (-not [IO.Directory]::Exists($parent)) { throw 'NAS output directory is unavailable.' }
        $parents += $parent
    }
    foreach ($parent in ($parents | Select-Object -Unique)) {
        $probe = [IO.Path]::Combine($parent, '.pi-card-write-probe-' + [guid]::NewGuid().ToString('N'))
        $stream = $null
        try {
            $stream = [IO.File]::Open($probe, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
            $stream.WriteByte(0); $stream.Flush($true); $stream.Dispose(); $stream = $null
        } finally {
            if ($null -ne $stream) { $stream.Dispose() }
            if ([IO.File]::Exists($probe)) { [IO.File]::Delete($probe) }
        }
    }
}

function Test-PiCardAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    try {
        $principal = New-Object Security.Principal.WindowsPrincipal($identity)
        return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } finally { $identity.Dispose() }
}

function Get-PiCardBootUserDataState {
    param($Plan)
    # Read existing drive letters only. Never mount, assign a letter, or alter partitions.
    $disk = Get-Disk -Number $Plan.TargetDiskNumber -ErrorAction Stop
    Assert-PiCardDisk $disk $Plan
    $observed = @()
    foreach ($partition in @(Get-Partition -DiskNumber $Plan.TargetDiskNumber -ErrorAction Stop)) {
        $letter = [string]$partition.DriveLetter
        if ($letter -notmatch '^[A-Za-z]$') { continue }
        $volume = Get-Volume -DriveLetter $letter -ErrorAction SilentlyContinue
        if ($null -eq $volume -or $volume.FileSystem -notin @('FAT', 'FAT32')) { continue }
        $base = $letter + ':\'
        if (-not [IO.File]::Exists($base + 'config.txt') -or
            -not [IO.File]::Exists($base + 'cmdline.txt') -or
            -not [IO.File]::Exists($base + 'user-data')) { continue }
        $stream = [IO.File]::OpenRead($base + 'user-data')
        try { $observed += Get-PiCardStreamSha256 $stream }
        finally { $stream.Dispose() }
    }
    if ($observed.Count -eq 1) {
        if ($observed[0] -eq $Plan.UserDataSha256.ToLowerInvariant()) { return 'verified_boot_file_hash' }
        return 'boot_file_hash_mismatch'
    }
    return 'pending_first_boot'
}

function Invoke-PiCardWriter {
    param([string]$PrivatePlanPath, [switch]$OnlyValidate)
    $plan = $null; $receipt = $null; $canRecordFailure = $false; $writeStarted = $false
    $imageStream = $null; $userStream = $null; $stdoutStream = $null; $stderrStream = $null; $process = $null
    try {
        Assert-PiCardUncPath $PrivatePlanPath
        $plan = [IO.File]::ReadAllText($PrivatePlanPath) | ConvertFrom-Json -ErrorAction Stop
        Assert-PiCardPlan $plan $PrivatePlanPath
        Test-PiCardNasOutputs $plan
        $canRecordFailure = -not $OnlyValidate
        $disk = Get-Disk -Number $plan.TargetDiskNumber -ErrorAction Stop
        Assert-PiCardDisk $disk $plan
        if (@(Get-Process -Name 'rpi-imager' -ErrorAction SilentlyContinue).Count -gt 0) {
            throw 'Another Raspberry Pi Imager process is running; close it before this operation.'
        }
        if (-not [IO.File]::Exists($plan.ImagerPath)) { throw 'Pinned Imager executable is missing.' }
        $version = [Diagnostics.FileVersionInfo]::GetVersionInfo($plan.ImagerPath).ProductVersion
        if ($version -notmatch '^v?2\.0\.12(?:\.0)?$') { throw 'Installed Imager version does not match the pinned version.' }
        # Sharing permits readers but prevents concurrent edits/deletion of either input.
        $imageStream = [IO.File]::Open($plan.ImagePathUNC, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
        $userStream = [IO.File]::Open($plan.UserDataPathUNC, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
        if ($imageStream.Length -eq 0 -or $userStream.Length -eq 0) { throw 'An input file is empty.' }
        $imageHash = Get-PiCardStreamSha256 $imageStream
        $userHash = Get-PiCardStreamSha256 $userStream
        if ($imageHash -ne $plan.CompressedSha256.ToLowerInvariant() -or
            $userHash -ne $plan.UserDataSha256.ToLowerInvariant()) { throw 'Input hash mismatch.' }
        if ($OnlyValidate) {
            $disk = Get-Disk -Number $plan.TargetDiskNumber -ErrorAction Stop
            Assert-PiCardDisk $disk $plan
            return [ordered]@{Status='validated_no_card_write'; CardWriteStarted=$false; CustomizationVerified=$false; ReceiptSaved=$false}
        }
        if (-not (Test-PiCardAdministrator)) { throw 'An administrator process is required for the card write.' }
        $receipt = [ordered]@{
            Status='preparing'; StartedAt=[DateTime]::UtcNow.ToString('o'); CardWriteStarted=$false
            TargetDiskNumber=$plan.TargetDiskNumber; TargetSizeBytes=$plan.TargetSizeBytes
            TargetUniqueId=$plan.TargetUniqueId; TargetHostName=$plan.TargetHostName
            CompressedSha256=$imageHash; ExpectedExtractedSha256=$plan.ExtractedSha256
            UserDataSha256=$userHash; ImagerVersion=$version; VerificationDisabled=$false
            CustomizationStatus='pending_first_boot'; CustomizationVerified=$false
        }
        Save-PiCardReceipt $plan.ReceiptPathUNC $receipt
        $stdoutStream = [IO.File]::Open($plan.StdoutPathUNC, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
        $stderrStream = [IO.File]::Open($plan.StderrPathUNC, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
        $runtime = [IO.Path]::Combine([IO.Path]::GetDirectoryName($plan.ReceiptPathUNC), 'imager-runtime-' + [guid]::NewGuid().ToString('N'))
        $null = [IO.Directory]::CreateDirectory($runtime)
        $arguments = New-PiCardImagerArguments $plan
        $start = New-Object Diagnostics.ProcessStartInfo
        $start.FileName = $plan.ImagerPath
        $start.Arguments = (($arguments | ForEach-Object { ConvertTo-PiCardWindowsArgument $_ }) -join ' ')
        $start.UseShellExecute = $false; $start.CreateNoWindow = $true
        $start.WindowStyle = [Diagnostics.ProcessWindowStyle]::Hidden
        $start.RedirectStandardOutput = $true; $start.RedirectStandardError = $true
        foreach ($variable in @('TEMP', 'TMP', 'APPDATA', 'LOCALAPPDATA', 'XDG_CACHE_HOME', 'XDG_CONFIG_HOME')) {
            $start.EnvironmentVariables[$variable] = $runtime
        }
        $process = New-Object Diagnostics.Process
        $process.StartInfo = $start
        # Final identity and process checks occur after hashing and immediately before launch.
        $disk = Get-Disk -Number $plan.TargetDiskNumber -ErrorAction Stop
        Assert-PiCardDisk $disk $plan
        if (@(Get-Process -Name 'rpi-imager' -ErrorAction SilentlyContinue).Count -gt 0) {
            throw 'Another Imager process appeared; no card write was started.'
        }
        if (-not $process.Start()) { throw 'Imager did not start.' }
        $writeStarted = $true
        $receipt.CardWriteStarted = $true; $receipt.Status = 'write_in_progress'
        Save-PiCardReceipt $plan.ReceiptPathUNC $receipt
        $stdoutCopy = $process.StandardOutput.BaseStream.CopyToAsync($stdoutStream)
        $stderrCopy = $process.StandardError.BaseStream.CopyToAsync($stderrStream)
        while (-not $process.WaitForExit(500)) {
            if ($stdoutCopy.IsFaulted -or $stderrCopy.IsFaulted) {
                $process.Kill()
                throw 'NAS output streaming failed; this invocation stopped its own Imager process.'
            }
        }
        $stdoutCopy.GetAwaiter().GetResult(); $stderrCopy.GetAwaiter().GetResult()
        $stdoutStream.Flush($true); $stderrStream.Flush($true)
        $receipt.ExitCode = $process.ExitCode
        $receipt.CompletedAt = [DateTime]::UtcNow.ToString('o')
        if ($process.ExitCode -ne 0) { throw 'Imager returned a failure exit code.' }
        # CLI verification remains enabled. This is distinct from customisation readback.
        $receipt.Status = 'write_verified'
        try { $receipt.CustomizationStatus = Get-PiCardBootUserDataState $plan }
        catch { $receipt.CustomizationStatus = 'pending_first_boot'; $receipt.ReadbackError = $_.Exception.ToString() }
        $receipt.CustomizationVerified = $receipt.CustomizationStatus -eq 'verified_boot_file_hash'
        Save-PiCardReceipt $plan.ReceiptPathUNC $receipt
        $status = 'write_verified'
        if ($receipt.CustomizationStatus -eq 'boot_file_hash_mismatch') { $status = 'customization_mismatch' }
        return [ordered]@{Status=$status; CardWriteStarted=$true; CustomizationVerified=$receipt.CustomizationVerified; ReceiptSaved=$true}
    } catch {
        $failure = $_
        $saved = $false
        if ($canRecordFailure -and $null -ne $plan) {
            try {
                if ($null -eq $receipt) { $receipt = [ordered]@{StartedAt=[DateTime]::UtcNow.ToString('o')} }
                $receipt.Status = 'failed'; $receipt.CardWriteStarted = $writeStarted
                $receipt.FailedAt = [DateTime]::UtcNow.ToString('o')
                $receipt.Error = $failure.Exception.ToString()
                Save-PiCardReceipt $plan.ReceiptPathUNC $receipt
                $saved = $true
            } catch { $saved = $false }
        }
        return [ordered]@{Status='failed'; CardWriteStarted=$writeStarted; CustomizationVerified=$false; ReceiptSaved=$saved}
    } finally {
        # Never touch any process except the exact one launched by this invocation.
        if ($null -ne $process) {
            try { if ($writeStarted -and -not $process.HasExited) { $process.Kill(); $process.WaitForExit() } } catch {}
            $process.Dispose()
        }
        foreach ($stream in @($stdoutStream, $stderrStream, $imageStream, $userStream)) {
            if ($null -ne $stream) { $stream.Dispose() }
        }
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    $result = Invoke-PiCardWriter -PrivatePlanPath $PlanPath -OnlyValidate:$ValidateOnly
    $result | ConvertTo-Json -Compress
    if ($result.Status -in @('validated_no_card_write', 'write_verified')) { exit 0 }
    exit 1
}
