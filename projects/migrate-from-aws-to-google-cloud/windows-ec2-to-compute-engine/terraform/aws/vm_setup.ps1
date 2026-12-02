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

# First-boot setup for the source EC2 instance, which EC2Launch v2 runs once:
# brings the data volume online as D:, installs IIS with ASP.NET 4.8, serves a
# sample site from D:\site, records each boot in D:\evidence\boots.log, and sets
# Windows Update to notify only, so no automatic restart interrupts replication.
#
# Terraform renders this file with templatefile(), so don't add a dollar sign or
# a percent sign followed by an opening brace.

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$dataVolumeId = '${data_volume_id}'
if ($dataVolumeId -notmatch '^vol-[0-9a-f]{8,17}$') {
    throw "Unexpected EBS volume ID: $dataVolumeId"
}

$siteDir = 'D:\site'
$evidenceDir = 'D:\evidence'
$recorderPath = 'C:\ProgramData\SampleApp\Record-Boot.ps1'

function Invoke-NativeCommand {
    param(
        [Parameter(Mandatory)] [string] $FilePath,
        [Parameter(Mandatory)] [string[]] $ArgumentList
    )
    & $FilePath @ArgumentList
    if ($LASTEXITCODE -ne 0) {
        throw "$FilePath exited with code $LASTEXITCODE."
    }
}

# Notify about updates without installing them, so no automatic restart
# interrupts this setup or replication. scripts/post_migration.ps1 removes this
# policy.
$updatePolicyKey = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU'
if (-not (Test-Path -Path $updatePolicyKey)) {
    New-Item -Path $updatePolicyKey -Force | Out-Null
}
Set-ItemProperty -Path $updatePolicyKey -Name 'AUOptions' -Value 2 -Type DWord
Set-ItemProperty -Path $updatePolicyKey -Name 'NoAutoRebootWithLoggedOnUsers' -Value 1 -Type DWord

# Terraform attaches the data volume after the instance starts. On Nitro
# instances, the disk serial number starts with the volume ID without the hyphen.
$serialPrefix = $dataVolumeId.Replace('-', '')
$disk = $null
for ($attempt = 0; $attempt -lt 60 -and $null -eq $disk; $attempt++) {
    $disk = Get-Disk | Where-Object { $_.SerialNumber -like "$serialPrefix*" } | Select-Object -First 1
    if ($null -eq $disk) {
        Start-Sleep -Seconds 10
    }
}
if ($null -eq $disk) {
    throw "Data volume $dataVolumeId isn't attached."
}

# Bring new disks online automatically, so D: comes back online on Compute
# Engine hardware.
Set-StorageSetting -NewDiskPolicy OnlineAll
if ($disk.IsOffline) {
    Set-Disk -Number $disk.Number -IsOffline $false
}
if ($disk.IsReadOnly) {
    Set-Disk -Number $disk.Number -IsReadOnly $false
}
if ($disk.PartitionStyle -eq 'RAW') {
    Initialize-Disk -Number $disk.Number -PartitionStyle GPT
    New-Partition -DiskNumber $disk.Number -UseMaximumSize -DriveLetter D |
        Format-Volume -FileSystem NTFS -NewFileSystemLabel 'appdata' -Confirm:$false |
        Out-Null
}
if (-not (Test-Path -Path 'D:\')) {
    throw 'The data volume has no D: drive.'
}

$feature = Install-WindowsFeature -Name 'Web-Server', 'Web-Asp-Net45'
if (-not $feature.Success) {
    throw 'Failed to install IIS and ASP.NET 4.8.'
}

New-Item -ItemType Directory -Force -Path @(
    $siteDir,
    (Join-Path -Path $siteDir -ChildPath 'App_Code'),
    $evidenceDir,
    (Split-Path -Path $recorderPath -Parent)
) | Out-Null

# The handler mapping serves /healthz without a file extension, and the
# response headers don't reveal the IIS or ASP.NET version.
Set-Content -Path (Join-Path -Path $siteDir -ChildPath 'web.config') -Encoding UTF8 -Value @'
<?xml version="1.0" encoding="utf-8"?>
<configuration>
  <system.web>
    <compilation targetFramework="4.8" />
    <httpRuntime targetFramework="4.8" enableVersionHeader="false" />
  </system.web>
  <system.webServer>
    <handlers>
      <add name="Healthz" path="healthz" verb="GET,HEAD" type="HealthzHandler" resourceType="Unspecified" preCondition="integratedMode" />
    </handlers>
    <defaultDocument enabled="true">
      <files>
        <clear />
        <add value="default.aspx" />
      </files>
    </defaultDocument>
    <security>
      <requestFiltering removeServerHeader="true" />
    </security>
    <httpProtocol>
      <customHeaders>
        <remove name="X-Powered-By" />
      </customHeaders>
    </httpProtocol>
  </system.webServer>
</configuration>
'@

Set-Content -Path (Join-Path -Path $siteDir -ChildPath 'App_Code\HealthzHandler.cs') -Encoding UTF8 -Value @'
using System.Web;

// Answers the load balancer health check at /healthz (web.config maps this path).
public class HealthzHandler : IHttpHandler
{
    public bool IsReusable
    {
        get { return true; }
    }

    public void ProcessRequest(HttpContext context)
    {
        context.Response.ContentType = "text/plain";
        context.Response.Write("Healthy");
    }
}
'@

Set-Content -Path (Join-Path -Path $siteDir -ChildPath 'default.aspx') -Encoding UTF8 -Value @'
<%@ Page Language="C#" %>
<%@ Import Namespace="System.IO" %>
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <title>Sample IIS site</title>
</head>
<body>
    <h1>Served by <%: Environment.MachineName %></h1>
    <p>Windows Server, IIS, and ASP.NET 4.8, with the site content on D:.</p>
    <h2>Boot log (D:\evidence\boots.log)</h2>
    <pre><%: File.Exists(@"D:\evidence\boots.log") ? File.ReadAllText(@"D:\evidence\boots.log") : "No boots recorded yet." %></pre>
</body>
</html>
'@

# Replace the inherited permissions, which let any local user add files, so
# only SYSTEM (S-1-5-18) and Administrators (S-1-5-32-544) can write. IIS reads
# static files as IUSR (S-1-5-17) and runs page code as the application pool
# identity, which belongs to IIS_IUSRS (S-1-5-32-568).
$ownerGrants = @('/grant:r', '*S-1-5-18:(OI)(CI)F', '/grant:r', '*S-1-5-32-544:(OI)(CI)F')
$iisUsersGrant = @('/grant:r', '*S-1-5-32-568:(OI)(CI)RX')
$anonymousUserGrant = @('/grant:r', '*S-1-5-17:(OI)(CI)RX')
Invoke-NativeCommand -FilePath 'icacls.exe' -ArgumentList (@($siteDir, '/inheritance:r') + $ownerGrants + $iisUsersGrant + $anonymousUserGrant)
Invoke-NativeCommand -FilePath 'icacls.exe' -ArgumentList (@($evidenceDir, '/inheritance:r') + $ownerGrants + $iisUsersGrant)
Invoke-NativeCommand -FilePath 'icacls.exe' -ArgumentList (@((Split-Path -Path $recorderPath -Parent), '/inheritance:r') + $ownerGrants)

$appCmd = Join-Path -Path $env:windir -ChildPath 'System32\inetsrv\appcmd.exe'
Invoke-NativeCommand -FilePath $appCmd -ArgumentList @('set', 'vdir', 'Default Web Site/', "-physicalPath:$siteDir")

New-NetFirewallRule -DisplayName 'Sample site HTTP' -Direction Inbound -Protocol TCP -LocalPort 80 -Action Allow | Out-Null

# Record each boot on D: so boots.log shows the EC2 boots followed by the
# Compute Engine boots.
Set-Content -Path $recorderPath -Encoding UTF8 -Value @'
# Appends this boot's platform details to D:\evidence\boots.log.
$ErrorActionPreference = 'Stop'
for ($attempt = 0; $attempt -lt 60 -and -not (Test-Path -Path 'D:\evidence'); $attempt++) {
    Start-Sleep -Seconds 5
}
$system = Get-CimInstance -ClassName Win32_ComputerSystem
$os = Get-CimInstance -ClassName Win32_OperatingSystem
$ubr = (Get-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion').UBR
$line = '{0} host={1} manufacturer="{2}" model="{3}" firmware={4} os="{5}" build={6}.{7}' -f @(
    (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'),
    $env:COMPUTERNAME,
    $system.Manufacturer,
    $system.Model,
    $env:firmware_type,
    $os.Caption,
    $os.BuildNumber,
    $ubr
)
Add-Content -Path 'D:\evidence\boots.log' -Value $line -Encoding ASCII
'@

$taskAction = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$recorderPath`""
$taskTrigger = New-ScheduledTaskTrigger -AtStartup
$taskPrincipal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$taskSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName 'RecordBoot' -Action $taskAction -Trigger $taskTrigger -Principal $taskPrincipal -Settings $taskSettings -Force | Out-Null
Start-ScheduledTask -TaskName 'RecordBoot'

$healthy = $false
for ($attempt = 0; $attempt -lt 30 -and -not $healthy; $attempt++) {
    try {
        $response = Invoke-WebRequest -Uri 'http://localhost/healthz' -UseBasicParsing -TimeoutSec 30
        $healthy = $response.Content -eq 'Healthy'
    } catch {
        Write-Output "Waiting for the sample site: $($_.Exception.Message)"
    }
    if (-not $healthy) {
        Start-Sleep -Seconds 10
    }
}
if (-not $healthy) {
    throw 'The sample site isn''t healthy.'
}
Write-Output 'The sample site is healthy.'
