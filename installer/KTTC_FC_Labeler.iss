#ifndef MyAppVersion
  #define MyAppVersion "2.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\Tool_Gan_Nhan"
#endif

[Setup]
AppId={{B7D8E21A-5F3C-4A8E-9C1B-2E6F8D4A7C31}
AppName=KTTC_FC Video Labeler
AppVersion={#MyAppVersion}
AppPublisher=KTTC_FC
DefaultDirName={autopf}\KTTC_FC_Labeler
PrivilegesRequired=lowest
DisableDirPage=no
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=KTTC_FC_Labeler_Setup
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
UninstallDisplayIcon={app}\Chay_app_gan_nhan.exe

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Tạo biểu tượng trên Desktop"; GroupDescription: "Tùy chọn bổ sung:"

[Dirs]
Name: "{app}\VIDEO"; Flags: uninsneveruninstall
Name: "{app}\KET_QUA"; Flags: uninsneveruninstall

[Files]
Source: "{#SourceDir}\Chay_app_gan_nhan.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\Huong_Dan_Su_Dung.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\data\*"; DestDir: "{app}\data"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SourceDir}\VIDEO\DAT_VIDEO_VAO_DAY.txt"; DestDir: "{app}\VIDEO"; Flags: onlyifdoesntexist uninsneveruninstall
Source: "{#SourceDir}\KET_QUA\THU_MUC_KET_QUA.txt"; DestDir: "{app}\KET_QUA"; Flags: onlyifdoesntexist uninsneveruninstall

[Icons]
Name: "{autoprograms}\KTTC_FC Video Labeler\KTTC_FC Video Labeler"; Filename: "{app}\Chay_app_gan_nhan.exe"; WorkingDir: "{app}"
Name: "{autoprograms}\KTTC_FC Video Labeler\Gỡ cài đặt KTTC_FC Video Labeler"; Filename: "{uninstallexe}"
Name: "{autodesktop}\KTTC_FC Video Labeler"; Filename: "{app}\Chay_app_gan_nhan.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\Chay_app_gan_nhan.exe"; Description: "Mở KTTC_FC Video Labeler ngay sau khi cài đặt"; Flags: nowait postinstall skipifsilent
