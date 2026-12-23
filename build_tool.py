"""
Script đóng gói công cụ Gán Nhãn Video thành bộ phân phối độc lập (Standalone Distribution).

Cấu trúc đầu ra:
dist/Tool_Gan_Nhan/
├── data/                  (Toàn bộ binary, python, dll, web assets, ffmpeg)
├── VIDEO/                 (Thư mục chứa video cần gán nhãn)
├── KET_QUA/               (Thư mục lưu các file .json kết quả)
├── Chay_app_gan_nhan.exe  (File thực thi chạy ứng dụng)
└── Huong_Dan_Su_Dung.txt  (Hướng dẫn sử dụng cho người gán nhãn)
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass



def write_distribution_docs(tool_out_dir: Path) -> None:
    """Create or refresh VIDEO/KET_QUA placeholders and Huong_Dan_Su_Dung.txt."""
    video_dir = tool_out_dir / "VIDEO"
    video_dir.mkdir(parents=True, exist_ok=True)
    readme_video = video_dir / "DAT_VIDEO_VAO_DAY.txt"
    readme_video.write_text(
        "Hãy sao chép các file video cần gán nhãn (mp4, mov, avi, mkv, webm) vào thư mục này.\n"
        "Hoặc sử dụng tính năng Pull video trực tiếp từ Web KTTC_FC ở góc trên bên trái ứng dụng.\n"
        "Sau đó mở file Chay_app_gan_nhan.exe (hoặc shortcut ngoài Desktop) để bắt đầu.\n",
        encoding="utf-8",
    )

    ket_qua_dir = tool_out_dir / "KET_QUA"
    ket_qua_dir.mkdir(parents=True, exist_ok=True)
    readme_kq = ket_qua_dir / "THU_MUC_KET_QUA.txt"
    readme_kq.write_text(
        "Thư mục này chứa các file .json kết quả gán nhãn cho từng video.\n"
        "Mỗi khi gán xong một bước, dữ liệu sẽ tự động lưu tạm vào đây (trạng thái Đang gán).\n"
        "Nhấn Ctrl + S thủ công cho từng video để xác nhận Xong (chỉ cần gán >= 1 bước).\n",
        encoding="utf-8",
    )

    huong_dan_file = tool_out_dir / "Huong_Dan_Su_Dung.txt"
    huong_dan_file.write_text(
        "=======================================================\n"
        "        HƯỚNG DẪN SỬ DỤNG TOOL GÁN NHÃN VIDEO\n"
        "=======================================================\n\n"
        "1. Nguồn video cần gán:\n"
        "   - Cách A (Online): Chọn tên người gán nhãn trong mục 'Đồng bộ Web' và bấm 'Pull 5 video'.\n"
        "   - Cách B (Offline): Copy video vào thư mục [VIDEO] và bấm 'Mở'.\n\n"
        "2. Khởi động công cụ:\n"
        "   - Mở từ shortcut 'KTTC_FC Video Labeler' trên Desktop / Start Menu,\n"
        "     hoặc bấm đúp file [Chay_app_gan_nhan.exe].\n"
        "   - Cửa sổ ứng dụng sẽ tự động mở lên.\n\n"
        "3. Thực hiện gán nhãn & Auto-save:\n"
        "   - Chọn video từ danh sách bên trái.\n"
        "   - Chọn bước thao tác (B1 - B9) và đánh dấu 3 mốc: START (S), KEY (K), END (E).\n"
        "   - Mỗi khi gán xong 1 bước, hệ thống TỰ ĐỘNG LƯU tạm (trạng thái: Đang gán).\n"
        "   - QUAN TRỌNG: Chỉ cần gán >= 1 bước, nhấn thủ công [Ctrl + S] (hoặc nút 'Xác nhận xong')\n"
        "     cho từng video để xác nhận hoàn thành (trạng thái: Xong).\n\n"
        "4. Nhận & gửi kết quả:\n"
        "   - File .json được lưu tự động trong thư mục [KET_QUA].\n"
        "   - Nếu dùng chế độ Online, bấm 'Lưu & Upload' hoặc 'Upload tất cả' để đẩy lên Web.\n"
        "   - Nếu dùng Offline, nén và gửi lại thư mục [KET_QUA].\n\n"
        "Lưu ý: Không xóa hoặc đổi tên thư mục [data] vì chứa các thành phần cốt lõi của ứng dụng.\n"
        "=======================================================\n",
        encoding="utf-8",
    )


def find_iscc() -> Optional[Path]:
    """Locate Inno Setup 6 compiler (ISCC.exe) on Windows."""
    for cmd_name in ("iscc", "ISCC"):
        found = shutil.which(cmd_name)
        if found:
            return Path(found)

    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Inno Setup 6" / "ISCC.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def build_installer(root_dir: Path, tool_out_dir: Path, version: str = "2.0.0") -> Optional[Path]:
    """Compile dist/KTTC_FC_Labeler_Setup.exe from dist/Tool_Gan_Nhan using Inno Setup 6."""
    iss_file = root_dir / "installer" / "KTTC_FC_Labeler.iss"
    if not iss_file.exists():
        print(f"[!] Không tìm thấy script Inno Setup: {iss_file}")
        return None

    iscc_path = find_iscc()
    if not iscc_path:
        print("[!] Không tìm thấy Inno Setup 6 (ISCC.exe). Bỏ qua bước tạo Setup .exe.")
        print("    Cài đặt bằng lệnh: winget install -e --id JRSoftware.InnoSetup")
        return None

    print(f"\n[*] Đang tạo bộ cài đặt Windows (.exe) bằng Inno Setup: {iscc_path}")
    cmd = [
        str(iscc_path),
        f"/DMyAppVersion={version}",
        f"/DSourceDir={tool_out_dir}",
        str(iss_file),
    ]
    proc = subprocess.run(cmd, cwd=str(root_dir))
    if proc.returncode != 0:
        print(f"[!] Inno Setup thất bại với mã lỗi {proc.returncode}")
        return None

    setup_exe = root_dir / "dist" / "KTTC_FC_Labeler_Setup.exe"
    if not setup_exe.exists():
        print(f"[!] Không tìm thấy file đầu ra: {setup_exe}")
        return None

    return setup_exe


def build_standalone_bundle(root_dir: Path, tool_out_dir: Path) -> None:
    dist_dir = root_dir / "dist"
    pyinstaller_raw_dir = dist_dir / "Chay_app_gan_nhan"

    # 1. Kiểm tra môi trường PyInstaller
    try:
        import PyInstaller
        print(f"[*] Đã tìm thấy PyInstaller: phiên bản {PyInstaller.__version__}")
    except ImportError:
        print("[*] Đang cài đặt PyInstaller vào môi trường hiện tại...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pyinstaller>=6.0.0"])

    # 2. Thu thập đường dẫn tài nguyên
    templates_dir = root_dir / "tools" / "video_labeler" / "templates"
    static_dir = root_dir / "tools" / "video_labeler" / "static"
    launcher_file = root_dir / "tools" / "video_labeler" / "launcher.py"

    if not launcher_file.exists():
        print(f"[!] Không tìm thấy file launcher: {launcher_file}")
        sys.exit(1)

    sep = ";" if sys.platform == "win32" else ":"

    # 3. Tìm binary ffmpeg từ imageio_ffmpeg
    ffmpeg_exe_src = None
    try:
        import imageio_ffmpeg
        candidate = imageio_ffmpeg.get_ffmpeg_exe()
        if candidate and Path(candidate).exists():
            ffmpeg_exe_src = Path(candidate)
            print(f"[*] Tìm thấy FFmpeg binary tại: {ffmpeg_exe_src}")
    except Exception as e:
        print(f"[!] Cảnh báo không thể lấy ffmpeg từ imageio_ffmpeg: {e}")

    # 4. Xóa thư mục build cũ nếu có
    if pyinstaller_raw_dir.exists():
        print(f"[*] Dọn dẹp thư mục cũ: {pyinstaller_raw_dir}")
        shutil.rmtree(pyinstaller_raw_dir, ignore_errors=True)
    if tool_out_dir.exists():
        print(f"[*] Dọn dẹp thư mục cũ: {tool_out_dir}")
        shutil.rmtree(tool_out_dir, ignore_errors=True)

    # 5. Cấu hình câu lệnh PyInstaller
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--onedir",
        "--contents-directory", "data",
        "--name", "Chay_app_gan_nhan",
        "--add-data", f"{templates_dir}{sep}templates",
        "--add-data", f"{templates_dir}{sep}tools/video_labeler/templates",
        "--add-data", f"{static_dir}{sep}static",
        "--add-data", f"{static_dir}{sep}tools/video_labeler/static",
        "--collect-all", "imageio_ffmpeg",
        "--collect-all", "cv2",
        "--collect-all", "flask",
        "--hidden-import", "jinja2",
        "--hidden-import", "werkzeug",
        str(launcher_file)
    ]

    print("[*] Đang thực thi lệnh PyInstaller...")
    print("    Lưu ý: Quá trình này có thể mất từ 1 - 2 phút...\n")
    proc = subprocess.run(cmd, cwd=str(root_dir))
    if proc.returncode != 0:
        print(f"\n[!] Quá trình build PyInstaller thất bại với mã lỗi {proc.returncode}")
        sys.exit(proc.returncode)

    # 6. Đổi tên thư mục thành Tool_Gan_Nhan
    if pyinstaller_raw_dir.exists():
        pyinstaller_raw_dir.rename(tool_out_dir)
        print(f"[*] Đã tổ chức thư mục phân phối tại: {tool_out_dir}")
    else:
        print(f"[!] Không tìm thấy thư mục đầu ra PyInstaller: {pyinstaller_raw_dir}")
        sys.exit(1)

    data_dir = tool_out_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    # 7. Sao chép trực tiếp ffmpeg.exe vào data nếu có
    if ffmpeg_exe_src and ffmpeg_exe_src.exists():
        dest_ffmpeg = data_dir / "ffmpeg.exe"
        if not dest_ffmpeg.exists():
            print(f"[*] Đang sao chép ffmpeg vào: {dest_ffmpeg}")
            shutil.copy2(ffmpeg_exe_src, dest_ffmpeg)


def main():
    parser = argparse.ArgumentParser(description="Đóng gói KTTC_FC Video Labeler & tạo file Setup .exe")
    parser.add_argument(
        "--installer-only",
        action="store_true",
        help="Bỏ qua bước build PyInstaller nếu dist/Tool_Gan_Nhan đã tồn tại, chỉ biên dịch Setup .exe",
    )
    parser.add_argument(
        "--skip-installer",
        action="store_true",
        help="Chỉ đóng gói PyInstaller, không chạy Inno Setup",
    )
    parser.add_argument(
        "--version",
        default="2.0.0",
        help="Phiên bản hiển thị trong bộ cài đặt Windows (mặc định: 2.0.0)",
    )
    args = parser.parse_args()

    root_dir = Path(__file__).resolve().parent
    dist_dir = root_dir / "dist"
    tool_out_dir = dist_dir / "Tool_Gan_Nhan"
    exe_path = tool_out_dir / "Chay_app_gan_nhan.exe"

    print("=======================================================")
    print("      BẮT ĐẦU ĐÓNG GÓI TOOL GÁN NHÃN VIDEO")
    print("=======================================================\n")

    if args.installer_only:
        if not exe_path.exists():
            print(f"[!] Không tìm thấy bản đóng gói tại: {exe_path}")
            print("    Hãy chạy lại không có cờ --installer-only để build trước.")
            sys.exit(1)
        print(f"[*] Sử dụng bản đóng gói hiện có tại: {tool_out_dir}")
    else:
        build_standalone_bundle(root_dir, tool_out_dir)

    # 8-9. Tạo/cập nhật thư mục VIDEO, KET_QUA và Huong_Dan_Su_Dung.txt
    write_distribution_docs(tool_out_dir)

    setup_exe = None
    if not args.skip_installer:
        setup_exe = build_installer(root_dir, tool_out_dir, version=args.version)
        if args.installer_only and setup_exe is None:
            sys.exit(1)

    print("\n=======================================================")
    print("       ĐÓNG GÓI HOÀN TẤT THÀNH CÔNG!")
    print("=======================================================")
    print(f"Thư mục sản phẩm: {tool_out_dir}")
    print("Cấu trúc:")
    print(f"  ├── {tool_out_dir.name}/")
    print(f"  │   ├── data/                 (Thư viện và engine)")
    print(f"  │   ├── VIDEO/                (Thư mục video đầu vào)")
    print(f"  │   ├── KET_QUA/              (Thư mục file json kết quả)")
    print(f"  │   ├── Chay_app_gan_nhan.exe (File chạy)")
    print(f"  │   └── Huong_Dan_Su_Dung.txt (File hướng dẫn)")
    if setup_exe:
        size_mb = setup_exe.stat().st_size / (1024 * 1024)
        print(f"  └── {setup_exe.name} ({size_mb:.1f} MB)  <-- File cài đặt Windows")
    print("=======================================================\n")


if __name__ == "__main__":
    main()
