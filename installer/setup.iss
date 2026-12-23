; Inno Setup 6 script for Office WhatsApp Sender
; Per-user install (no Administrator rights required) + HKCU Explorer context menu + SendTo shortcut.
; Preserves %APPDATA%\OfficeWhatsAppSender\data.db and settings across upgrades and uninstalls.

#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif

#define MyAppName "Office WhatsApp Sender"
#define MyAppShortName "Office WhatsApp"
#define MyAppExeName "OfficeWhatsAppSender.exe"
#define MyAppPublisher "Office Automation Tools"

[Setup]
AppId={{8E746C12-90E1-4F6D-B3B8-24C9F5D8C101}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} v{#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\OfficeWhatsAppSender
DefaultGroupName={#MyAppName}
OutputDir=..\dist
OutputBaseFilename=OfficeWhatsAppSender-Setup-v{#MyAppVersion}
SetupIconFile=..\assets\app_icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=yes
DisableProgramGroupPage=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional icons:"; Flags: unchecked
Name: "contextmenu"; Description: "Add 'Send via Office WhatsApp' to Explorer right-click menu"; GroupDescription: "Windows Explorer integration:"
Name: "sendto"; Description: "Add 'Office WhatsApp' to Windows SendTo menu (multi-file friendly on Win 10/11)"; GroupDescription: "Windows Explorer integration:"

[Files]
Source: "..\dist\OfficeWhatsAppSender\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppShortName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon
Name: "{userappdata}\Microsoft\Windows\SendTo\{#MyAppShortName}"; Filename: "{app}\{#MyAppExeName}"; Parameters: "--send"; Tasks: sendto

[Registry]
; Per-user Windows Explorer context menu (HKCU - no Admin required)
Root: HKCU; Subkey: "Software\Classes\*\shell\OfficeWhatsAppSender"; ValueType: string; ValueName: ""; ValueData: "Send via Office WhatsApp"; Flags: uninsdeletekey; Tasks: contextmenu
Root: HKCU; Subkey: "Software\Classes\*\shell\OfficeWhatsAppSender"; ValueType: string; ValueName: "Icon"; ValueData: "{app}\{#MyAppExeName},0"; Tasks: contextmenu
Root: HKCU; Subkey: "Software\Classes\*\shell\OfficeWhatsAppSender\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" --send ""%1"""; Tasks: contextmenu

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent
