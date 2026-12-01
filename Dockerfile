FROM python:3.12-slim

WORKDIR /app
COPY server.py ./
COPY public ./public
COPY admin ./admin
RUN mkdir -p data/uploads

ENV HOST=0.0.0.0
ENV PORT=3000
EXPOSE 3000

CMD ["python", "server.py"]
