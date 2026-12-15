FROM docker:27-cli

RUN apk add --no-cache python3

ENV PYTHONUNBUFFERED=1
WORKDIR /proyecto
EXPOSE 19690
CMD ["python3", "/proyecto/manejador/server.py"]
