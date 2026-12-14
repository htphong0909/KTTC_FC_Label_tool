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

import os
import shutil
import subprocess
import sys
from pathlib import Path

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



def main():
    root_dir = Path(__file__).resolve().parent
    dist_dir = root_dir / "dist"
    build_dir = root_dir / "build"
    tool_out_dir = dist_dir / "Tool_Gan_Nhan"
    pyinstaller_raw_dir = dist_dir / "Chay_app_gan_nhan"

    print("=======================================================")
    print("      BẮT ĐẦU ĐÓNG GÓI TOOL GÁN NHÃN VIDEO")
    print("=======================================================\n")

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

    # 8. Tạo thư mục VIDEO và KET_QUA theo yêu cầu
    video_dir = tool_out_dir / "VIDEO"
    video_dir.mkdir(parents=True, exist_ok=True)
    readme_video = video_dir / "DAT_VIDEO_VAO_DAY.txt"
    readme_video.write_text(
        "Hãy sao chép các file video cần gán nhãn (mp4, mov, avi, mkv, webm) vào thư mục này.\n"
        "Sau đó mở file Chay_app_gan_nhan.exe ở thư mục ngoài để bắt đầu.\n",
        encoding="utf-8"
    )

    ket_qua_dir = tool_out_dir / "KET_QUA"
    ket_qua_dir.mkdir(parents=True, exist_ok=True)
    readme_kq = ket_qua_dir / "THU_MUC_KET_QUA.txt"
    readme_kq.write_text(
        "Thư mục này chứa các file .json kết quả gán nhãn cho từng video.\n"
        "Khi gán nhãn xong cho mỗi video, file .json tương ứng sẽ tự động lưu vào đây.\n",
        encoding="utf-8"
    )

    # 9. Tạo file Huong_Dan_Su_Dung.txt
    huong_dan_file = tool_out_dir / "Huong_Dan_Su_Dung.txt"
    huong_dan_file.write_text(
        "=======================================================\n"
        "        HƯỚNG DẪN SỬ DỤNG TOOL GÁN NHÃN VIDEO\n"
        "=======================================================\n\n"
        "1. Thêm video cần gán:\n"
        "   - Copy tất cả video cần gán nhãn vào thư mục [VIDEO].\n\n"
        "2. Khởi động công cụ:\n"
        "   - Bấm đúp chuột vào file [Chay_app_gan_nhan.exe].\n"
        "   - Cửa sổ ứng dụng sẽ tự động mở lên trên trình duyệt.\n\n"
        "3. Thực hiện gán nhãn:\n"
        "   - Chọn video từ danh sách bên trái.\n"
        "   - Chọn bước thao tác (B1 - B9) và đánh dấu 3 mốc: Bắt đầu (S), Then chốt (K), Kết thúc (E).\n"
        "   - Bấm 'Lưu nhãn (Ctrl + S)'. Ứng dụng sẽ tự động điền các khoảng nghỉ B0.\n\n"
        "4. Nhận kết quả:\n"
        "   - File kết quả gán nhãn định dạng .json sẽ tự động lưu vào thư mục [KET_QUA].\n"
        "   - Khi hoàn thành, người gán nhãn chỉ cần nén và gửi lại thư mục [KET_QUA].\n\n"
        "Lưu ý: Không xóa hoặc đổi tên thư mục [data] vì chứa các thành phần cốt lõi của ứng dụng.\n"
        "=======================================================\n",
        encoding="utf-8"
    )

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
    print("=======================================================\n")


if __name__ == "__main__":
    main()
