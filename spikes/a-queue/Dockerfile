# M0 spike (a) image: flow-control, flow-worker and the test sink. Throw-away.
FROM python:3.12-slim
ARG FLOW_VERSION=1
ENV PYTHONUNBUFFERED=1 FLOW_VERSION=${FLOW_VERSION}
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY flowspike ./flowspike
RUN useradd --uid 10001 --no-create-home flow && mkdir /data && chown flow /data
USER 10001
ENTRYPOINT ["python", "-m"]
