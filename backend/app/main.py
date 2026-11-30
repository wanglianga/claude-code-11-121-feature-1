from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .database import Base, engine
from .routers import checkin, clock, catalog, exchange, orders, payments


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(
    title="小剧场票务系统 API",
    version="1.0.0",
    description="留座、支付模拟器、检票一体化（不接真实票款）",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(catalog.router)
app.include_router(orders.router)
app.include_router(payments.router)
app.include_router(exchange.router)
app.include_router(checkin.router)
app.include_router(clock.router)


@app.get("/")
def root():
    return {"app": "theater-ticketing", "docs": "/docs"}
