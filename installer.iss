; Instalador opcional para Windows con Inno Setup (https://jrsoftware.org/isinfo.php)
; 1) Generá el .exe con crear_exe.bat   2) Abrí este archivo en Inno Setup y presioná "Compile"
; El instalador queda en la carpeta "installer".
[Setup]
AppName=GestoPC
AppVersion=1.0.0
DefaultDirName={autopf}\GestoPC
DefaultGroupName=GestoPC
OutputDir=installer
OutputBaseFilename=GestoPC-Setup
Compression=lzma
SolidCompression=yes
PrivilegesRequired=lowest
UninstallDisplayName=GestoPC

[Tasks]
Name: "desktopicon"; Description: "Crear un acceso directo en el escritorio"; Flags: unchecked
Name: "startup"; Description: "Iniciar GestoPC automáticamente con Windows"; Flags: unchecked

[Files]
Source: "dist\GestoPC.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\GestoPC"; Filename: "{app}\GestoPC.exe"
Name: "{autodesktop}\GestoPC"; Filename: "{app}\GestoPC.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "GestoPC"; ValueData: """{app}\GestoPC.exe"""; Tasks: startup; Flags: uninsdeletevalue

[Run]
Filename: "{app}\GestoPC.exe"; Description: "Ejecutar GestoPC ahora"; Flags: nowait postinstall skipifsilent
