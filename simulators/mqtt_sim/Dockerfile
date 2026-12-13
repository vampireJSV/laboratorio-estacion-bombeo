FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_ROOT_USER_ACTION=ignore
WORKDIR /app
COPY mqtt_sim/requirements.txt mqtt_sim/requirements.txt
RUN pip install -r mqtt_sim/requirements.txt
COPY common common
COPY mqtt_sim mqtt_sim
USER nobody
CMD ["python", "-m", "mqtt_sim.publisher"]
