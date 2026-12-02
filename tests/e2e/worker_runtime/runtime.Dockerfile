ARG PRODUCTION_IMAGE
FROM ${PRODUCTION_IMAGE}
COPY runtime_fixture.py deny_network.py /opt/fixture/
ENTRYPOINT ["python", "/opt/fixture/runtime_fixture.py"]
