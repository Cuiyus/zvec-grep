ARG BASE_IMAGE
FROM ${BASE_IMAGE}
USER root
COPY candidate.tgz /tmp/candidate.tgz
RUN npm install -g /tmp/candidate.tgz && rm /tmp/candidate.tgz && zg --version
USER study
WORKDIR /app
