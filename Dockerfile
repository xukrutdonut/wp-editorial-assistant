FROM python:3.11-slim

# Install SSH tools and system packages
RUN apt-get update && apt-get install -y --no-install-recommends \
    sshpass \
    netcat-openbsd \

    openssh-client \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY editorial_reviewer.py .
COPY editorial_media.py .
COPY figure_gate.py .
COPY figure_audit.py .


ENV PYTHONUNBUFFERED=1
ENV SSH_HOST=89.117.169.108
ENV SSH_PORT=65002
ENV SSH_USER=u691704582
ENV SSH_PASS="Mayo-1968!"
ENV WP_PATH=/home/u691704582/domains/neuropediatoolkit.org/public_html/
ENV LLM_API_URL=http://192.168.0.100:8006/v1
ENV LLM_MODEL="qwen2.5-7b-instruct-int4-ov"
ENV BATCH_SIZE=10
ENV CYCLE_INTERVAL_HOURS=24
ENV AUTO_SAVE_PROPOSALS=true

CMD ["python3", "-u", "editorial_reviewer.py"]
