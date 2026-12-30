<#
.SYNOPSIS
Detects detached MSRyzen background worker.py processes locking python.exe under the install directory before an in-place upgrade.
#>
param(
  # Canonical script location is resources/payload/check-upgrade-lock.ps1 (two levels below install root).
  [string]$InstallDir = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
)

$ErrorActionPreference = "Stop"

try {
  $normalizedInstall = [System.IO.Path]::GetFullPath($InstallDir).TrimEnd('\', '/').ToLowerInvariant()
} catch {
  $normalizedInstall = $InstallDir.TrimEnd('\', '/').ToLowerInvariant()
}

try {
  $candidates = Get-CimInstance -ClassName Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" -ErrorAction Stop
} catch {
  Write-Warning "无法检测运行中的后台 Python 进程（fail-closed）：$($_.Exception.Message)"
  Write-Warning "Unable to inspect running Python processes (fail-closed): $($_.Exception.Message)"
  exit 2
}

$locks = @()
foreach ($proc in $candidates) {
  $exe = if ($proc.ExecutablePath) { $proc.ExecutablePath.Replace('/', '\').ToLowerInvariant() } else { "" }
  $cmd = if ($proc.CommandLine) { $proc.CommandLine } else { "" }
  $isWorker = ($cmd -match '(?i)(worker\.py|msryzen\.runtime\.worker)')
  $inInstallDir = ($exe -ne "" -and ($exe -eq $normalizedInstall -or $exe.StartsWith("$normalizedInstall\")))
  if ($isWorker -and $inInstallDir) {
    $locks += [PSCustomObject]@{
      PID            = $proc.ProcessId
      ExecutablePath = $proc.ExecutablePath
      CommandLine    = $cmd
    }
  }
}

if ($locks.Count -eq 0) {
  Write-Host "OK: No active MSRyzen worker.py processes are locking '$InstallDir'."
  exit 0
}

Write-Warning "检测到 $($locks.Count) 个正在运行的后台质谱计算任务（worker.py）正占用安装目录中的 python.exe："
Write-Warning "Detected $($locks.Count) active MSRyzen background worker process(es) locking python.exe in '$InstallDir':"
foreach ($item in $locks) {
  Write-Warning ("  - PID {0}: {1}" -f $item.PID, $item.ExecutablePath)
  if ($item.CommandLine) {
    Write-Warning ("    CMD: {0}" -f $item.CommandLine)
  }
}
Write-Warning "请等待后台计算完成，或在 MSRyzen 界面中取消全部后台任务后再执行覆盖升级。"
Write-Warning "Please wait for background jobs to finish or cancel them in MSRyzen before upgrading."
exit 1
