ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY --chmod=0444 server.py /app/server.py
COPY --chmod=0555 static/ /app/static/
USER 65534:65534
EXPOSE 8080
CMD ["python3", "/app/server.py"]
