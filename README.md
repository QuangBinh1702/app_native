# HR Robot — Native desktop (project độc lập trong `app_native/`)

Thư mục này là **một project Python riêng**: gồm UI (`native/`), bản sao **`config/`**, **`src/`** (vision / pipeline), thư mục **`models/`** và **`data/`**, không cần import từ phần còn lại của repo cha khi chạy từ đây.

- Embeddings: **Chroma HTTP API** (`native/embedding_store.py`), Docker image `chromadb/chroma:0.5.23`.
- Điểm danh: **multipart** `user_ids` + `image` (xem `native/attendance_client.py`).

## Cấu trúc

| Thành phần | Mô tả |
|------------|--------|
| `native/` | Ứng dụng PySide6, Chroma client, HTTP attendance |
| `config/` | Cấu hình dùng chung (đường dẫn model, camera, `BASE_DIR` = thư mục `app_native`) |
| `src/` | Mã nhận diện / pipeline (bản sao từ repo gốc) |
| `models/` | File ONNX/RKNN (sao chép từ repo gốc hoặc `scripts/download_models.py` ở repo cha) |
| `data/` | SQLite mặc định (`DATABASE_URL` trong `config/settings.py`) |

Chạy: `python -m native` — `native/main.py` thêm **thư mục gốc `app_native`** vào `sys.path` để `import config` và `import src...` hoạt động.

## Cài đặt

```bash
cd app_native
uv sync
```

## Cấu hình

```bash
copy .env.example .env
```

- `APP_NATIVE_CHECKIN_URL` / `APP_NATIVE_CHECKOUT_URL` — API meetings (multipart).
- Biến camera / model: xem `config/settings.py` và `.env` (đường dẫn mặc định trỏ tới `models/` trong project này).

## Chạy

```bash
cd app_native
uv run python -m native
```

Hoặc từ repo cha:

```bash
uv run --project app_native python -m native
```

(Khi đó vẫn cần `config/` và `src/` nằm **trong** `app_native/`.)

## Đồng bộ mã từ repo cha

Khi pipeline ở repo gốc được sửa, có thể cập nhật bản sao:

```bash
# Ví dụ từ thư mục cha HR_Robot
cp -r config/* app_native/config/
cp -r src/* app_native/src/
```

Model lớn nên quản lý riêng (copy hoặc script tải) vào `app_native/models/`.

## Gỡ lỗi

- **Thiếu model ONNX**: kiểm tra `models/` và biến `*_MODEL_PATH` trong `.env`.
- **Chroma**: `docker compose -f docker-compose.yml up -d` trong `app_native/`.

uv run python -m native
uv run python main.py 