# 用 JDK 直接編譯 HarmonyMusic.jar（不需要 Maven / Gradle）
# 用法： 在這個資料夾開 PowerShell，執行  powershell -ExecutionPolicy Bypass -File build.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# paper-api 與它編譯期需要的 transitive 相依（執行時由伺服器提供）
$deps = @{
  "paper-api.jar"       = "https://repo.papermc.io/repository/maven-public/io/papermc/paper/paper-api/26.1.2.build.72-stable/paper-api-26.1.2.build.72-stable.jar"
  "gson.jar"            = "https://repo1.maven.org/maven2/com/google/code/gson/gson/2.11.0/gson-2.11.0.jar"
  "adventure-api.jar"   = "https://repo1.maven.org/maven2/net/kyori/adventure-api/4.26.1/adventure-api-4.26.1.jar"
  "adventure-key.jar"   = "https://repo1.maven.org/maven2/net/kyori/adventure-key/4.26.1/adventure-key-4.26.1.jar"
  "annotations.jar"     = "https://repo1.maven.org/maven2/org/jetbrains/annotations/24.1.0/annotations-24.1.0.jar"
  "bungeecord-chat.jar" = "https://repo.papermc.io/repository/maven-public/net/md-5/bungeecord-chat/1.21-R0.2-deprecated+build.21/bungeecord-chat-1.21-R0.2-deprecated+build.21.jar"
}

New-Item -ItemType Directory -Force -Path libs, build\classes | Out-Null
foreach ($name in $deps.Keys) {
  $path = "libs\$name"
  if (-not (Test-Path $path)) { Write-Host "下載 $name ..."; Invoke-WebRequest $deps[$name] -OutFile $path }
}

# 找到 javac 與 jar（Oracle 的 javapath 捷徑可能沒有 jar，往 JDK 安裝目錄找）
$javac = "javac"
$jar = (Get-Command jar -ErrorAction SilentlyContinue).Source
if (-not $jar) {
  $jar = Get-ChildItem "C:\Program Files\Java","C:\Program Files\Eclipse Adoptium" -Recurse -Filter jar.exe -ErrorAction SilentlyContinue |
         Select-Object -First 1 -ExpandProperty FullName
}
if (-not $jar) { throw "找不到 jar 工具，請確認已安裝 JDK 21 以上。" }

$cp = (Get-ChildItem libs\*.jar | ForEach-Object { $_.FullName }) -join ";"
$sources = Get-ChildItem -Recurse src\main\java -Filter *.java | ForEach-Object { $_.FullName }

Write-Host "編譯中..."
& $javac --release 21 -encoding UTF-8 -cp $cp -d build\classes $sources
if ($LASTEXITCODE -ne 0) { throw "javac 編譯失敗" }

Copy-Item src\main\resources\* build\classes -Force
& $jar --create --file HarmonyMusic.jar -C build\classes .
if ($LASTEXITCODE -ne 0) { throw "jar 打包失敗" }

Write-Host "`n完成！產出： $(Resolve-Path HarmonyMusic.jar)" -ForegroundColor Green
Write-Host "把 HarmonyMusic.jar 丟進伺服器的 plugins 資料夾，重啟伺服器即可。"
