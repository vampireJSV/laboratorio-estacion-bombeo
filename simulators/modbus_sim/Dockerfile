FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_ROOT_USER_ACTION=ignore
WORKDIR /app
COPY modbus_sim/requirements.txt modbus_sim/requirements.txt
RUN pip install -r modbus_sim/requirements.txt
COPY common common
COPY modbus_sim modbus_sim
USER nobody
CMD ["python", "-m", "modbus_sim.server"]
