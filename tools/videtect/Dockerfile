# Công cụ nhận diện tiếng Việt (giai đoạn 1 phụ đề): Whisper nghe thử tiếng + OCR phụ đề in sẵn. Chỉ đọc NAS.
FROM hgvm-movie:latest
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-vie \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir faster-whisper==1.2.1 nvidia-cublas-cu12==12.9.1.4 nvidia-cudnn-cu12==9.10.2.21
ENV LD_LIBRARY_PATH=/opt/venv/lib/python3.12/site-packages/nvidia/cublas/lib:/opt/venv/lib/python3.12/site-packages/nvidia/cudnn/lib \
    HF_HOME=/models
