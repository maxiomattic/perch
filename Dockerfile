FROM python:3.13-slim
WORKDIR /app
COPY perch ./perch
RUN useradd --system --home /data perch && mkdir -p /data && chown perch /data
USER perch
ENV PERCH_BIND=0.0.0.0 PERCH_PORT=8080 PERCH_DATA=/data
EXPOSE 8080
VOLUME /data
HEALTHCHECK CMD python -c "import urllib.request,os;urllib.request.urlopen('http://127.0.0.1:8080/healthz')" || exit 1
CMD ["python", "-m", "perch"]
