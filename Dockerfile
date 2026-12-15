FROM python:3.10-slim
RUN apt-get update && apt-get install -y ffmpeg fontconfig curl && rm -rf /var/lib/apt/lists/*
RUN mkdir -p /usr/share/fonts/truetype/montserrat && curl -sL "https://github.com" -o /usr/share/fonts/truetype/montserrat/Montserrat-ExtraBold.ttf && fc-cache -f -v
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
EXPOSE 10000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "10000"]
