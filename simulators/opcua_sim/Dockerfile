FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_ROOT_USER_ACTION=ignore
WORKDIR /app
COPY opcua_sim/requirements.txt opcua_sim/requirements.txt
RUN pip install -r opcua_sim/requirements.txt
COPY common common
COPY opcua_sim opcua_sim
USER nobody
CMD ["python", "-m", "opcua_sim.server"]
