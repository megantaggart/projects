$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\tools\Write-PiCard.ps1')

$script:Checks = 0
function Assert-True([bool]$Value, [string]$Name) {
    if (-not $Value) { throw "Synthetic guard test failed: $Name" }
    $script:Checks++
}
function Assert-Rejected([scriptblock]$Action, [string]$Name) {
    $rejected = $false
    try { & $Action } catch { $rejected = $true }
    Assert-True $rejected $Name
}
function New-SyntheticPlan {
    return [pscustomobject]@{
        TargetDiskNumber=2; TargetSizeBytes=[long]127865454592; TargetUniqueId='synthetic-reader-identity'
        TargetHostName='k3s-cp-02'; EraseAuthorized=$true
        ImagePathUNC='\\synthetic-nas\share\images\source.img.xz'
        CompressedSha256=('a' * 64); ExtractedSha256=('b' * 64)
        UserDataPathUNC='\\synthetic-nas\share\private\user-data'
        UserDataSha256=('c' * 64)
        ImagerPath='C:\Program Files\Raspberry Pi Ltd\Imager\rpi-imager.exe'
        ExpectedImagerVersion='v2.0.12'
        ReceiptPathUNC='\\synthetic-nas\share\private\receipt.json'
        StdoutPathUNC='\\synthetic-nas\share\private\stdout.log'
        StderrPathUNC='\\synthetic-nas\share\private\stderr.log'
        LogPathUNC='\\synthetic-nas\share\private\imager.log'
    }
}
function New-SyntheticDisk {
    return [pscustomobject]@{
        Number=2; Size=[long]127865454592; UniqueId='synthetic-reader-identity'
        BusType='USB'; IsBoot=$false; IsSystem=$false; IsOffline=$false; IsReadOnly=$false
    }
}

$planPath = '\\synthetic-nas\share\private\plan.json'
$plan = New-SyntheticPlan
Assert-PiCardPlan $plan $planPath
Assert-PiCardDisk (New-SyntheticDisk) $plan
Assert-True $true 'approved synthetic plan and disk accepted'
foreach ($property in @('IsBoot', 'IsSystem', 'IsOffline', 'IsReadOnly')) {
    $disk = New-SyntheticDisk; $disk.$property = $true
    Assert-Rejected { Assert-PiCardDisk $disk $plan } "reject $property disk"
}
foreach ($case in @(
    @{Field='Number'; Value=3}, @{Field='Size'; Value=[long]127865454593},
    @{Field='UniqueId'; Value='different-reader'}, @{Field='BusType'; Value='NVMe'},
    @{Field='IsSystem'; Value=$null}, @{Field='Number'; Value=$null},
    @{Field='Size'; Value=$null}, @{Field='UniqueId'; Value=$null},
    @{Field='Number'; Value='2'}, @{Field='Size'; Value='127865454592'}
)) {
    $disk = New-SyntheticDisk; $disk.($case.Field) = $case.Value
    Assert-Rejected { Assert-PiCardDisk $disk $plan } ('reject changed ' + $case.Field)
}
foreach ($case in @(
    @{Field='EraseAuthorized'; Value=$false}, @{Field='EraseAuthorized'; Value='true'},
    @{Field='TargetDiskNumber'; Value=-1}, @{Field='TargetDiskNumber'; Value='2'},
    @{Field='TargetSizeBytes'; Value=[long]1000000000},
    @{Field='TargetSizeBytes'; Value=[long]8000000000000},
    @{Field='TargetUniqueId'; Value=''}, @{Field='TargetHostName'; Value='agent'},
    @{Field='CompressedSha256'; Value='invalid'}, @{Field='ExtractedSha256'; Value=('g' * 64)},
    @{Field='UserDataSha256'; Value=('c' * 63)},
    @{Field='ImagePathUNC'; Value='C:\image.img.xz'},
    @{Field='ImagePathUNC'; Value='\\.\PhysicalDrive2'},
    @{Field='ImagePathUNC'; Value='\\?\UNC\synthetic-nas\share\image.img.xz'},
    @{Field='UserDataPathUNC'; Value='\\other-nas\share\user-data'},
    @{Field='StdoutPathUNC'; Value='\\synthetic-nas\share\private\receipt.json'},
    @{Field='StderrPathUNC'; Value='\\synthetic-nas\share\..\private\err.log'},
    @{Field='LogPathUNC'; Value='\\synthetic-nas\share\private\log.txt:stream'},
    @{Field='ImagerPath'; Value='C:\temporary\rpi-imager.exe'},
    @{Field='ExpectedImagerVersion'; Value='v2.0.13'}
)) {
    $bad = New-SyntheticPlan; $bad.($case.Field) = $case.Value
    Assert-Rejected { Assert-PiCardPlan $bad $planPath } ('reject invalid ' + $case.Field)
}
Assert-Rejected { Assert-PiCardUncPath '\\localhost\share\file' } 'reject local share'
Assert-Rejected { Assert-PiCardUncPath '\\synthetic-nas\share\NUL' } 'reject device filename'
$missing = New-SyntheticPlan; $missing.PSObject.Properties.Remove('TargetUniqueId')
Assert-Rejected { Assert-PiCardPlan $missing $planPath } 'reject missing disk identity'
$unknown = New-SyntheticPlan; $unknown | Add-Member NoteProperty EnableWritingSystemDrives $true
Assert-Rejected { Assert-PiCardPlan $unknown $planPath } 'reject unrecognised bypass flag'
Assert-True ((ConvertTo-PiCardWindowsArgument '') -ceq '""') 'quote empty argument'
Assert-True ((ConvertTo-PiCardWindowsArgument 'a b') -ceq '"a b"') 'quote spaces'
Assert-True ((ConvertTo-PiCardWindowsArgument 'a"b') -ceq '"a\"b"') 'escape embedded quote'
Assert-True ((ConvertTo-PiCardWindowsArgument 'x\') -ceq '"x\\"') 'double trailing backslash'
Assert-True ((ConvertTo-PiCardWindowsArgument '\\nas\share\a b') -ceq '"\\nas\share\a b"') 'preserve UNC argument'
$arguments = @(New-PiCardImagerArguments $plan)
Assert-True ($arguments[0] -ceq '--cli') 'use CLI mode'
Assert-True ($arguments[2] -ceq $plan.ExtractedSha256) 'pass uncompressed verification hash'
Assert-True ($arguments -contains '--disable-eject') 'retain card for readback'
Assert-True ($arguments -notcontains '--disable-verify') 'verification stays enabled'
Assert-True ($arguments -notcontains '--enable-writing-system-drives') 'never enable system-disk writes'
Assert-True ($arguments[-1] -ceq '\\.\PhysicalDrive2') 'construct target exclusively from validated number'
$second = New-SyntheticPlan; $second.TargetHostName = 'k3s-cp-03'
Assert-PiCardPlan $second $planPath
Assert-True $true 'second approved hostname accepted'
Write-Output ("Passed {0} synthetic guard checks; no disk enumeration or card writes performed." -f $script:Checks)
