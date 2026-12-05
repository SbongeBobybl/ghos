FROM python:3.12-slim-bookworm AS engine-build
RUN apt-get update && apt-get install -y --no-install-recommends g++ \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY cpp_engine/src ./cpp_engine/src
COPY cpp_engine/third_party ./cpp_engine/third_party
RUN g++ -std=c++20 -O3 -DNDEBUG -pthread -Icpp_engine/third_party \
    cpp_engine/src/main.cpp -o hydrogen_grid_engine \
    && ./hydrogen_grid_engine --self-test

FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HYDROGEN_GRID_CPP_ENGINE=/app/cpp_engine/bin/hydrogen_grid_engine \
    HGP_LSTM_CACHE=/app/var/cache/lstm \
    HGP_REQUIRE_AUTH=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements ./requirements
RUN python -m pip install --no-cache-dir -r requirements/runtime.txt -r requirements/server.txt \
    && python -m pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu -r requirements/forecast.txt \
    && python -m pip install --no-cache-dir -r requirements/audit.txt
COPY app.py ./app.py
COPY backend ./backend
COPY static ./static
COPY deploy ./deploy
COPY --from=engine-build /build/hydrogen_grid_engine ./cpp_engine/bin/hydrogen_grid_engine
RUN mkdir -p /app/var/cache/lstm \
    && python -c "import torch, flask, gunicorn, pyomo, highspy; print('CPU forecast and audit dependencies installed:', torch.__version__)"
EXPOSE 10000
CMD ["gunicorn", "--config", "deploy/gunicorn.conf.py", "deploy.render_wsgi:application"]
