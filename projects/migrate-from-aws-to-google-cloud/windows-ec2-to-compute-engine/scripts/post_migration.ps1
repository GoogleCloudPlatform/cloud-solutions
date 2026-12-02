# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Compute Engine startup script (windows-startup-script-ps1) for the migrated VM
# and its test clones. At each boot, the script does the following:
#
# - Uninstalls EC2Launch v2 and the SSM Agent, which only work on AWS.
# - Points Windows at Google's Windows KMS server (kms.windows.googlecloud.com)
#   if needed, and activates Windows against it. On builds with the licensing
#   issue that KB5136489 fixes, it uses the registry and the Software Licensing
#   API instead of the licensing WMI methods.
# - Checks that Windows syncs time with the metadata server, and configures it
#   if needed.
# - Removes the policy that limits Windows Update to notifications.
# - Prints this boot's boot log entry and the health of the sample site.
#
# The guest environment writes the output to serial port 1. Each line starts
# with "post-migration:", and the last line starts with "post-migration: done".

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$kmsHost = 'kms.windows.googlecloud.com'
$kmsPort = 1688
$sppKey = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\SoftwareProtectionPlatform'
$timeServer = 'metadata.google.internal'
$bootLog = 'D:\evidence\boots.log'
$windowsApplicationId = '55c92734-d682-4d71-983e-d6ec3f16059f'
$uninstallKeys = @(
    'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
)
$failedSteps = 0

function Write-Status {
    param([Parameter(Mandatory)] [string] $Message)
    Write-Output "post-migration: $Message"
}

function Invoke-Step {
    param(
        [Parameter(Mandatory)] [string] $Name,
        [Parameter(Mandatory)] [scriptblock] $Action
    )
    try {
        & $Action
    } catch {
        $script:failedSteps++
        Write-Status "ERROR in the $Name step: $($_.Exception.Message)"
    }
}

function Get-WindowsLicense {
    $license = Get-CimInstance -ClassName SoftwareLicensingProduct -Filter "ApplicationID = '$windowsApplicationId' AND PartialProductKey IS NOT NULL" |
        Select-Object -First 1
    if ($null -eq $license) {
        throw 'Windows has no installed product key.'
    }
    $license
}

function Get-UninstallEntry {
    param([Parameter(Mandatory)] [string] $DisplayNamePrefix)
    @(Get-ItemProperty -Path $uninstallKeys -ErrorAction SilentlyContinue |
            Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -like "$DisplayNamePrefix*" })
}

function Get-SppEventData {
    # Returns the values of the newest matching Software Protection event,
    # joined with ', '. In event 12288 (activation request), the third value is
    # the KMS host and port, such as kms.windows.googlecloud.com:1688. In event
    # 12289 (KMS response), the first value is the activation result code, such
    # as 0x00000000.
    param(
        [Parameter(Mandatory)] [int] $Id,
        [Parameter(Mandatory)] [datetime] $Since
    )
    # Get-WinEvent returns the newest event first.
    $sppEvent = Get-WinEvent -FilterHashtable @{ LogName = 'Application'; ProviderName = 'Microsoft-Windows-Security-SPP'; Id = $Id; StartTime = $Since } -MaxEvents 1 -ErrorAction SilentlyContinue
    if ($null -ne $sppEvent) {
        @($sppEvent.Properties | ForEach-Object { $_.Value }) -join ', '
    }
}

function Invoke-SlActivateProduct {
    # Activates a product with SLActivateProduct in the Software Licensing API,
    # without the licensing WMI methods.
    param([Parameter(Mandatory)] [guid] $SkuId)
    if (-not ('PostMigration.Slc' -as [type])) {
        Add-Type -Namespace 'PostMigration' -Name 'Slc' -MemberDefinition @'
[DllImport("slc.dll")]
public static extern int SLOpen(out IntPtr phSLC);
[DllImport("slc.dll")]
public static extern int SLClose(IntPtr hSLC);
[DllImport("slcext.dll", CharSet = CharSet.Unicode)]
public static extern int SLActivateProduct(IntPtr hSLC, ref Guid pProductSkuId, uint cbAppSpecificData, IntPtr pvAppSpecificData, IntPtr pActivationInfo, string pwszProxyServer, ushort wProxyPort);
'@
    }
    $handle = [IntPtr]::Zero
    $hresult = [PostMigration.Slc]::SLOpen([ref] $handle)
    if ($hresult -ne 0) {
        throw ('SLOpen failed with 0x{0:X8}.' -f $hresult)
    }
    try {
        $hresult = [PostMigration.Slc]::SLActivateProduct($handle, [ref] $SkuId, 0, [IntPtr]::Zero, [IntPtr]::Zero, $null, 0)
        if ($hresult -ne 0) {
            throw ('SLActivateProduct failed with 0x{0:X8}.' -f $hresult)
        }
    } finally {
        [PostMigration.Slc]::SLClose($handle) | Out-Null
    }
}

Invoke-Step -Name 'AWS agents' -Action {
    foreach ($product in 'Amazon EC2Launch', 'Amazon SSM Agent') {
        $entries = @(Get-UninstallEntry -DisplayNamePrefix $product)
        if ($entries.Count -eq 0) {
            Write-Status "$product isn't installed."
            continue
        }

        # Prefer an installer bundle's quiet uninstaller, which also removes the
        # bundle's MSI package. Otherwise, uninstall the MSI package directly.
        $bundle = $entries | Where-Object { $_.PSObject.Properties['QuietUninstallString'] } | Select-Object -First 1
        $package = $entries | Where-Object { $_.PSObject.Properties['WindowsInstaller'] -and $_.WindowsInstaller -eq 1 } | Select-Object -First 1
        if ($null -eq $bundle -and $null -eq $package) {
            throw "$product has no quiet uninstaller."
        }

        # Exit code 1618 means that another installation is in progress, which
        # can happen while Windows finishes setting up the guest environment.
        $exitCode = 1618
        for ($attempt = 0; $attempt -lt 10 -and $exitCode -eq 1618; $attempt++) {
            if ($attempt -gt 0) {
                Start-Sleep -Seconds 30
            }
            if ($null -ne $bundle) {
                $process = Start-Process -FilePath 'cmd.exe' -ArgumentList "/d /s /c `"$($bundle.QuietUninstallString) /norestart`"" -Wait -PassThru -WindowStyle Hidden
            } else {
                $process = Start-Process -FilePath 'msiexec.exe' -ArgumentList @('/x', $package.PSChildName, '/qn', '/norestart') -Wait -PassThru
            }
            $exitCode = $process.ExitCode
        }
        # 1605 means that the product isn't installed, and 3010 means that the
        # uninstall finishes at the next restart.
        if ($exitCode -notin @(0, 1605, 3010)) {
            throw "Uninstalling $product failed with exit code $exitCode."
        }
        if (@(Get-UninstallEntry -DisplayNamePrefix $product).Count -gt 0) {
            if ($exitCode -eq 3010) {
                Write-Status "Scheduled $product uninstall to finish at the next restart."
                continue
            }
            throw "$product is still installed after its uninstaller exited with code $exitCode."
        }
        Write-Status "Uninstalled $product."
    }
}

Invoke-Step -Name 'activation' -Action {
    $license = Get-WindowsLicense
    $service = Get-CimInstance -ClassName SoftwareLicensingService
    $since = Get-Date

    # A product-level KMS host overrides the service-level KMS host.
    $configuredHost = if ($license.KeyManagementServiceMachine) { $license.KeyManagementServiceMachine } else { $service.KeyManagementServiceMachine }
    try {
        if ($configuredHost -ne $kmsHost) {
            Write-Status "Pointing Windows at $($kmsHost):$kmsPort instead of '$configuredHost'."
            if ($license.KeyManagementServiceMachine) {
                Invoke-CimMethod -InputObject $license -MethodName ClearKeyManagementServiceMachine | Out-Null
            }
            Invoke-CimMethod -InputObject $service -MethodName SetKeyManagementServiceMachine -Arguments @{ MachineName = $kmsHost } | Out-Null
            Invoke-CimMethod -InputObject $service -MethodName SetKeyManagementServicePort -Arguments @{ PortNumber = [uint32] $kmsPort } | Out-Null
        }

        # Activate now, because an activation from AWS can keep the license
        # status at Licensed until Windows detects the new hardware. Activate
        # throws if the KMS server doesn't answer.
        Invoke-CimMethod -InputObject $license -MethodName Activate | Out-Null
        Invoke-CimMethod -InputObject $service -MethodName RefreshLicenseStatus | Out-Null
    } catch {
        # Windows Server 2025 build 26100.33822 fails the licensing WMI methods
        # with 0x80041008 (Invalid parameter) until you install KB5136489 or a
        # later cumulative update. Instead, set the KMS host in the registry,
        # where the Software Protection service reads it, and activate with
        # the Software Licensing API.
        $knownIssue = $_.FullyQualifiedErrorId -like 'HRESULT 0x80041008*' -or
            ($_.Exception -is [Microsoft.Management.Infrastructure.CimException] -and $_.Exception.NativeErrorCode -eq 'InvalidParameter')
        if (-not $knownIssue) {
            throw
        }
        Write-Status 'The licensing WMI methods fail with 0x80041008 (fixed in KB5136489), so activating with the Software Licensing API.'
        $productSppKey = Join-Path -Path $sppKey -ChildPath "$windowsApplicationId\$($license.ID)"
        if (Test-Path -Path $productSppKey) {
            Remove-ItemProperty -Path $productSppKey -Name 'KeyManagementServiceName', 'KeyManagementServicePort' -ErrorAction SilentlyContinue
        }
        Set-ItemProperty -Path $sppKey -Name 'KeyManagementServiceName' -Value $kmsHost -Type String
        Set-ItemProperty -Path $sppKey -Name 'KeyManagementServicePort' -Value "$kmsPort" -Type String
        Invoke-SlActivateProduct -SkuId $license.ID
    }

    # The Software Protection service logs event 12288 when it sends an
    # activation request to the KMS server, and event 12289 with the result
    # when the KMS server answers.
    $response = $null
    for ($attempt = 0; $attempt -lt 12 -and $null -eq $response; $attempt++) {
        if ($attempt -gt 0) {
            Start-Sleep -Seconds 5
        }
        $response = Get-SppEventData -Id 12289 -Since $since
    }
    $license = Get-WindowsLicense
    $service = Get-CimInstance -ClassName SoftwareLicensingService
    # LicenseStatus 1 means Licensed.
    Write-Status "Windows license status: $($license.LicenseStatus) ($($license.Name)), KMS host: $($service.KeyManagementServiceMachine)."
    if ($null -eq $response) {
        throw "Windows didn't get an answer from $kmsHost."
    }
    $server = (Get-SppEventData -Id 12288 -Since $since) -split ', ' | Select-Object -Index 2
    $result = $response -split ', ' | Select-Object -First 1
    Write-Status "KMS activation result from $($server): $result"
    if ($result -ne '0x00000000' -or $license.LicenseStatus -ne 1) {
        throw "Windows isn't activated."
    }
    if ($server -notlike "$kmsHost*") {
        throw "Windows activated against '$server' instead of $kmsHost."
    }
}

Invoke-Step -Name 'time sync' -Action {
    $source = (& w32tm.exe /query /source | Out-String).Trim()
    if ($source -notlike "$timeServer*") {
        Write-Status "Configuring time sync with $timeServer (current source: $source)."
        & w32tm.exe /config "/manualpeerlist:$timeServer" /syncfromflags:manual /update | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "w32tm /config exited with code $LASTEXITCODE."
        }
        Restart-Service -Name 'w32time'
        # The first resync can fail before the service has time data, so poll
        # the time source instead of relying on the exit code.
        & w32tm.exe /resync /rediscover | Out-Null
        for ($attempt = 0; $attempt -lt 12 -and $source -notlike "$timeServer*"; $attempt++) {
            Start-Sleep -Seconds 5
            $source = (& w32tm.exe /query /source | Out-String).Trim()
        }
    }
    Write-Status "Time source: $source."
    if ($source -notlike "$timeServer*") {
        throw "Windows doesn't sync time with $timeServer."
    }
}

Invoke-Step -Name 'Windows Update' -Action {
    $updatePolicyKey = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU'
    if (Test-Path -Path $updatePolicyKey) {
        Remove-ItemProperty -Path $updatePolicyKey -Name 'AUOptions', 'NoAutoRebootWithLoggedOnUsers' -ErrorAction SilentlyContinue
    }
    Write-Status 'Automatic Windows updates are on.'
}

Invoke-Step -Name 'boot log' -Action {
    # The RecordBoot task also runs at startup, so wait until the boot log has
    # an entry for this boot.
    $bootTime = (Get-CimInstance -ClassName Win32_OperatingSystem).LastBootUpTime.ToUniversalTime()
    $recorded = $false
    for ($attempt = 0; $attempt -lt 18 -and -not $recorded; $attempt++) {
        if (Test-Path -Path $bootLog) {
            foreach ($line in Get-Content -Path $bootLog) {
                $timestamp = [datetime]::MinValue
                $parsed = [datetime]::TryParse(($line -split ' ')[0], [cultureinfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::AdjustToUniversal, [ref] $timestamp)
                if ($parsed -and $timestamp -ge $bootTime.AddMinutes(-1)) {
                    $recorded = $true
                }
            }
        }
        if (-not $recorded) {
            Start-Sleep -Seconds 10
        }
    }
    if (Test-Path -Path $bootLog) {
        foreach ($line in Get-Content -Path $bootLog) {
            Write-Status "boot log: $line"
        }
    }
    if (-not $recorded) {
        throw "No entry for this boot in $bootLog."
    }
}

Invoke-Step -Name 'sample site' -Action {
    $health = $null
    for ($attempt = 0; $attempt -lt 12 -and $null -eq $health; $attempt++) {
        try {
            $health = (Invoke-WebRequest -Uri 'http://localhost/healthz' -UseBasicParsing -TimeoutSec 30).Content
        } catch {
            Start-Sleep -Seconds 10
        }
    }
    if ($null -eq $health) {
        throw "The sample site doesn't answer at http://localhost/healthz."
    }
    Write-Status "Sample site /healthz: $health"
}

if ($failedSteps -gt 0) {
    Write-Status "done with $failedSteps failed steps"
    exit 1
} else {
    Write-Status 'done'
}
