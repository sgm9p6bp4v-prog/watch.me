#requires -Version 5.1
<#
.SYNOPSIS
Creates a local Mailpit server key and a public certificate signing request.
.DESCRIPTION
Uses Windows Certificate Enrollment and the current user's CNG key store.
Only server.csr may be copied to the Mac. Keep server-key.pem on Windows.
No certificate is installed and no network or Mailpit settings are changed.
#>
[CmdletBinding()]
param(
    [Parameter()]
    [ValidateNotNullOrEmpty()]
    [string]$OutputDirectory = (Join-Path $env:USERPROFILE 'watch-me-mailpit-tls')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Write-PemFile {
    param(
        [string]$Path,
        [string]$Label,
        [string]$Base64
    )

    [void][Convert]::FromBase64String($Base64)
    $pem = "-----BEGIN $Label-----`r`n" + $Base64.Trim() +
        "`r`n-----END $Label-----`r`n"
    $bytes = [System.Text.Encoding]::ASCII.GetBytes($pem)
    $stream = [System.IO.File]::Open(
        $Path,
        [System.IO.FileMode]::CreateNew,
        [System.IO.FileAccess]::Write,
        [System.IO.FileShare]::None
    )
    try {
        $stream.Write($bytes, 0, $bytes.Length)
    }
    finally {
        $stream.Dispose()
    }
}

if ($env:OS -ne 'Windows_NT') {
    throw 'This script requires Windows and its Certificate Enrollment components.'
}

$outputPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath(
    $OutputDirectory
)
if ($outputPath.StartsWith('\\')) {
    throw 'Use a local Windows directory, not a network share, for the private key.'
}
if (Test-Path -LiteralPath $outputPath) {
    throw 'The output path already exists. Choose a new directory; nothing was overwritten.'
}

$currentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$systemUser = New-Object System.Security.Principal.SecurityIdentifier('S-1-5-18')
$allowedSids = @($currentUser.Value, $systemUser.Value)
$inheritance = [System.Security.AccessControl.InheritanceFlags]::ContainerInherit -bor
    [System.Security.AccessControl.InheritanceFlags]::ObjectInherit
$acl = New-Object System.Security.AccessControl.DirectorySecurity
$acl.SetOwner($currentUser)
$acl.SetAccessRuleProtection($true, $false)
foreach ($sid in @($currentUser, $systemUser)) {
    $rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
        $sid,
        [System.Security.AccessControl.FileSystemRights]::FullControl,
        $inheritance,
        [System.Security.AccessControl.PropagationFlags]::None,
        [System.Security.AccessControl.AccessControlType]::Allow
    )
    [void]$acl.AddAccessRule($rule)
}

# Apply and verify the restricted ACL before creating or exporting any key.
$directory = New-Item -ItemType Directory -Path $outputPath -ErrorAction Stop
Set-Acl -LiteralPath $directory.FullName -AclObject $acl
$verifiedAcl = Get-Acl -LiteralPath $directory.FullName
$rules = @($verifiedAcl.GetAccessRules(
    $true, $true, [System.Security.Principal.SecurityIdentifier]
))
if (-not $verifiedAcl.AreAccessRulesProtected -or $rules.Count -ne 2) {
    throw 'Cannot verify private directory permissions. No key was generated.'
}
foreach ($rule in $rules) {
    if ($rule.IsInherited -or
        $allowedSids -notcontains $rule.IdentityReference.Value -or
        $rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow -or
        $rule.FileSystemRights -ne [System.Security.AccessControl.FileSystemRights]::FullControl -or
        $rule.InheritanceFlags -ne $inheritance -or
        $rule.PropagationFlags -ne [System.Security.AccessControl.PropagationFlags]::None) {
        throw 'Unexpected private directory permissions. No key was generated.'
    }
}

$keyPath = Join-Path $directory.FullName 'server-key.pem'
$csrPath = Join-Path $directory.FullName 'server.csr'
$privateKey = $null
$keyCreated = $false
try {
    $rsa = New-Object -ComObject X509Enrollment.CObjectId
    $rsa.InitializeFromValue('1.2.840.113549.1.1.1')
    $privateKey = New-Object -ComObject X509Enrollment.CX509PrivateKey
    $privateKey.ProviderName = 'Microsoft Software Key Storage Provider'
    $privateKey.LegacyCsp = $false
    $privateKey.MachineContext = $false
    $privateKey.ContainerName = 'watch-me-mailpit-' + [Guid]::NewGuid().ToString('N')
    $privateKey.Algorithm = $rsa
    $privateKey.Length = 3072
    $privateKey.ExportPolicy = 3
    $privateKey.Create()
    $keyCreated = $true

    $subject = New-Object -ComObject X509Enrollment.CX500DistinguishedName
    $subject.Encode('CN=watch.me Mailpit Windows', 0)
    $sha256 = New-Object -ComObject X509Enrollment.CObjectId
    $sha256.InitializeFromValue('2.16.840.1.101.3.4.2.1')
    $request = New-Object -ComObject X509Enrollment.CX509CertificateRequestPkcs10
    $request.InitializeFromPrivateKey(1, $privateKey, '')
    $request.Subject = $subject
    $request.HashAlgorithm = $sha256
    $enrollment = New-Object -ComObject X509Enrollment.CX509Enrollment
    $enrollment.InitializeFromRequest($request)
    $csrBase64 = $enrollment.CreateRequest(1)

    Write-PemFile -Path $keyPath -Label 'PRIVATE KEY' -Base64 (
        $privateKey.Export('PKCS8_PRIVATEKEY', 1)
    )
    Write-PemFile -Path $csrPath -Label 'CERTIFICATE REQUEST' -Base64 $csrBase64
}
finally {
    # Delete only the unique CNG container created by this invocation, not the PEM.
    if ($keyCreated) {
        try {
            $privateKey.Delete()
        }
        catch {
            throw 'Could not delete this run''s temporary CNG key container. Keep the private files on Windows and report this cleanup failure.'
        }
    }
}

Write-Host ('Private key (keep on Windows): ' + $keyPath)
Write-Host ('Public signing request: ' + $csrPath)
Write-Host 'Copy only server.csr to the Mac for signing. Never copy server-key.pem.'
