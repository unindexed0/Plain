# Install the native Windows release. Uses the current user's PATH and needs no admin rights.
$ErrorActionPreference = 'Stop'
& {
    if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitOperatingSystem) {
        throw 'This installer needs 64-bit Windows.'
    }
    $repo = if ($env:PLAIN_REPO) { $env:PLAIN_REPO } else { 'unindexed0/Plain' }
    $version = $env:PLAIN_VERSION
    if (-not $repo -and (-not $version -or -not $env:PLAIN_DOWNLOAD)) {
        throw 'Use the installer from a Plain release or set PLAIN_REPO to its GitHub repository.'
    }
    if (-not $version) {
        $version = (Invoke-RestMethod -TimeoutSec 15 -Uri "https://api.github.com/repos/$repo/releases/latest").tag_name
    }
    if ($version -cnotmatch '^(v[0-9]+\.[0-9]+\.[0-9]+|dev)$') {
        throw 'I could not find a valid Plain release tag.'
    }

    $install = $env:PLAIN_HOME
    if (-not $install) { $install = Join-Path $env:LOCALAPPDATA 'Plain' }
    $install = [IO.Path]::GetFullPath($install).TrimEnd('\', '/')
    $parent = Split-Path -Parent $install
    if (-not $parent) { throw 'PLAIN_HOME needs to name an installation directory.' }
    $name = "plain-$version-x86_64-windows"
    $base = if ($env:PLAIN_DOWNLOAD) { $env:PLAIN_DOWNLOAD.TrimEnd('/') } else { "https://github.com/$repo/releases/download" }
    $url = "$base/$version/$name.tar.gz"

    New-Item -ItemType Directory -Path $parent -Force | Out-Null
    $lock = "$install.update-lock"
    New-Item -ItemType Directory -Path $lock | Out-Null
    $work = Join-Path $parent ('.plain-stage-' + [Guid]::NewGuid().ToString('N'))
    $backup = Join-Path $work 'previous'
    try {
        New-Item -ItemType Directory -Path $work | Out-Null
        $archive = Join-Path $work "$name.tar.gz"
        $checksum = "$archive.sha256"
        Write-Host "Downloading Plain $version for Windows x64"
        & curl.exe -fsSL --proto '=https,file' --proto-redir '=https' --connect-timeout 10 --max-time 180 $url -o $archive
        if ($LASTEXITCODE -ne 0) { throw "Release $version has no Windows x64 archive available." }
        & curl.exe -fsSL --proto '=https,file' --proto-redir '=https' --connect-timeout 10 --max-time 30 --max-filesize 4096 "$url.sha256" -o $checksum
        if ($LASTEXITCODE -ne 0) { throw 'I could not download the Plain release checksum.' }
        $digest = ((Get-Content -LiteralPath $checksum -TotalCount 1) -split '\s+')[0]
        if ($digest -notmatch '^[0-9a-f]{64}$' -or (Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash -ne $digest) {
            throw 'The download does not match its SHA-256. The installation was left in place.'
        }

        & tar.exe -xzf $archive -C $work
        if ($LASTEXITCODE -ne 0) { throw 'I could not unpack the Plain release.' }
        $bundle = Join-Path $work $name
        $plain = Join-Path $bundle 'bin/plain.exe'
        if (-not (Test-Path -LiteralPath $plain -PathType Leaf) -or
            -not (Test-Path -LiteralPath (Join-Path $bundle 'lib/plain/zig/zig.exe') -PathType Leaf) -or
            -not (Test-Path -LiteralPath (Join-Path $bundle 'lib/plain/gc/lib/libgc.a') -PathType Leaf)) {
            throw 'The archive is missing Plain or its bundled C toolchain.'
        }
        $reported = & $plain --version
        if ($LASTEXITCODE -ne 0 -or ($version -ne 'dev' -and $reported -notlike "plain $($version.Substring(1)) *")) {
            throw "The downloaded Plain does not report version $version."
        }
        $source = Join-Path $work 'ready.eng'
        Set-Content -LiteralPath $source -Encoding Ascii -Value 'say "Plain is ready.".'
        # Use the staged toolchain even when PLAIN_HOME points at an existing installation.
        $savedHome = $env:PLAIN_HOME
        try {
            $env:PLAIN_HOME = $bundle
            $ready = & $plain run $source
            if ($LASTEXITCODE -ne 0 -or $ready -ne 'Plain is ready.') {
                throw 'The downloaded release could not build and run its first program.'
            }
        } finally {
            $env:PLAIN_HOME = $savedHome
        }

        if (Test-Path -LiteralPath $install) {
            if (-not (Test-Path -LiteralPath (Join-Path $install '.plain-install') -PathType Leaf)) {
                throw "The directory $install does not contain a Plain installation."
            }
            [IO.Directory]::Move($install, $backup)
        }
        try {
            Set-Content -LiteralPath (Join-Path $bundle '.plain-install') -Encoding Ascii -Value $version
            [IO.Directory]::Move($bundle, $install)
        } catch {
            if (Test-Path -LiteralPath $backup) { [IO.Directory]::Move($backup, $install) }
            throw
        }

        $bin = Join-Path $install 'bin'
        if (-not $env:PLAIN_NO_MODIFY_PATH) {
            $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
            if ($bin -notin ($userPath -split ';')) {
                $newPath = if ($userPath) { "$($userPath.TrimEnd(';'));$bin" } else { $bin }
                [Environment]::SetEnvironmentVariable('Path', $newPath, 'User')
            }
            if ($bin -notin ($env:Path -split ';')) { $env:Path = "$bin;${env:Path}" }
        }
        Write-Host "Installed $reported in $bin"
        Write-Host 'In another terminal, open a new session to use plain.'
    } finally {
        if (-not (Test-Path -LiteralPath $backup) -or (Test-Path -LiteralPath $install)) {
            if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force }
        } else {
            Write-Warning "Previous installation kept at $backup"
        }
        Remove-Item -LiteralPath $lock -Force
    }
}
