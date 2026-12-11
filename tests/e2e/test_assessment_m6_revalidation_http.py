"""Offline revalidation is an operator mutation, never an owner/tenant-admin action."""
from contextlib import nullcontext
from uuid import uuid4
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from Api import routes as product_routes
from Api.assessment import routes,m6,worker

pytestmark=pytest.mark.e2e


def test_ordinary_owner_cannot_revalidate_saved_llm_result(monkeypatch):
    monkeypatch.setattr(routes,'owner',lambda request:7)
    monkeypatch.setattr(routes.database,'get_connection',lambda:nullcontext(object()))
    def denied(*_):raise PermissionError('SUPERADMIN_REQUIRED')
    monkeypatch.setattr(product_routes,'_require_superadmin',denied)
    def forbidden(*args,**kwargs):raise AssertionError('No retry or LLM for unauthorized owner')
    monkeypatch.setattr(m6,'retry',forbidden)
    app=FastAPI();app.include_router(routes.router)
    with TestClient(app) as client:
        response=client.post(f'/users/assessment/{uuid4()}/m6/{uuid4()}/revalidate')
    assert response.status_code==404


def test_operator_revalidation_explicitly_selects_no_network_mode(monkeypatch):
    aid,wid=uuid4(),uuid4();calls=[]
    monkeypatch.setattr(routes,'owner',lambda request:7)
    monkeypatch.setattr(routes.database,'get_connection',lambda:nullcontext(object()))
    monkeypatch.setattr(product_routes,'_require_superadmin',lambda c,user:None)
    def retry(c,identity,work,*,revalidate):
        calls.append((identity,work,revalidate));return {'queued':True,'work_id':str(work)}
    monkeypatch.setattr(m6,'retry',retry);monkeypatch.setattr(worker.dispatcher,'notify',lambda:None)
    app=FastAPI();app.include_router(routes.router)
    with TestClient(app) as client:response=client.post(f'/users/assessment/{aid}/m6/{wid}/revalidate')
    assert response.status_code==200 and response.json()['queued']
    assert calls==[(aid,wid,True)]
