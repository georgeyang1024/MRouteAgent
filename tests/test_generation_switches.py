import json
import pytest

from mrouteagent.agent import Agent
from mrouteagent.scheduler import Scheduler
from mrouteagent.tasks import TaskManager
from conftest import FakeLLM, add_model, sse
from mrouteagent.app import State, create_app
from starlette.testclient import TestClient


@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / 'data.db')
    add_model(state.db, 'm')
    fake = FakeLLM({'m': [sse('hi there')]})
    state.agent.http = fake.client()
    headers = {'Authorization': f'Bearer {state.db.new_default_token}'}
    with TestClient(create_app(state), headers=headers) as c:
        c.fake = fake
        yield c
import pytest


def make_agent(db):
    return Agent(db, Scheduler(db), None, FakeLLM({}).client())


def names(agent, session, settings, tmp_path):
    handlers, schemas = agent.toolset(session, settings, __import__('mrouteagent.tools.base', fromlist=['ToolContext']).ToolContext(cwd=str(tmp_path), settings=settings, db=agent.db))
    return set(handlers), {s['function']['name'] for s in schemas}


def test_generation_switches_and_card_gate(db, tmp_path):
    agent = make_agent(db)
    db.save_generation_service('image', {'protocol': 'openai', 'base_url': 'http://image', 'api_key': 'sk-image'})
    db.save_generation_service('video', {'protocol': 'openai', 'base_url': 'http://video', 'api_key': 'sk-video'})
    session = {'source': 'chat', 'options': json.dumps({'image_gen': True, 'video_gen': True})}
    handlers, schemas = names(agent, session, {}, tmp_path)
    assert {'generate_image', 'image_status', 'generate_video', 'video_status'} <= handlers
    assert {'generate_image', 'image_status', 'generate_video', 'video_status'} <= schemas
    session['options'] = json.dumps({'image_gen': False, 'video_gen': False})
    handlers, schemas = names(agent, session, {}, tmp_path)
    assert not {'generate_image', 'image_status', 'generate_video', 'video_status'} & handlers
    assert not {'generate_image', 'image_status', 'generate_video', 'video_status'} & schemas
    db.save_generation_service('image', {'base_url': ''})
    session['options'] = json.dumps({'image_gen': True, 'video_gen': True})
    handlers, _ = names(agent, session, {}, tmp_path)
    assert not {'generate_image', 'image_status'} & handlers
    assert {'generate_video', 'video_status'} <= handlers


def test_task_generation_switches(db, tmp_path):
    agent = make_agent(db)
    db.save_generation_service('image', {'protocol': 'openai', 'base_url': 'http://image', 'api_key': 'sk-image'})
    db.save_generation_service('video', {'protocol': 'openai', 'base_url': 'http://video', 'api_key': 'sk-video'})
    settings = {'task_generate_image': True, 'task_generate_video': True}
    handlers, _ = names(agent, {'source': 'mcp', 'options': '{}'}, settings, tmp_path)
    assert {'generate_image', 'image_status', 'generate_video', 'video_status'} <= handlers
    settings['task_generate_image'] = False
    handlers, _ = names(agent, {'source': 'mcp', 'options': '{}'}, settings, tmp_path)
    assert not {'generate_image', 'image_status'} & handlers
    assert {'generate_video', 'video_status'} <= handlers


def test_tool_gate_needs_a_key_except_for_comfyui(db, tmp_path):
    """已填写不等于可用：没密钥的 OpenAI 卡片不再装上注定失败的工具。"""
    agent = make_agent(db)
    db.save_generation_service('image', {'protocol': 'openai', 'base_url': 'http://image'})
    db.save_generation_service('video', {'protocol': 'comfyui', 'base_url': 'http://video'})
    session = {'source': 'chat', 'options': json.dumps({'image_gen': True, 'video_gen': True})}
    handlers, schemas = names(agent, session, {}, tmp_path)
    assert not {'generate_image', 'image_status'} & handlers
    assert not {'generate_image', 'image_status'} & schemas
    assert {'generate_video', 'video_status'} <= handlers
    assert {'generate_video', 'video_status'} <= schemas

    db.save_generation_service('image', {'api_key': 'sk-image-key'})
    handlers, _ = names(agent, session, {}, tmp_path)
    assert {'generate_image', 'image_status'} <= handlers


def test_comfy_router_without_key_does_not_install_tools(db, tmp_path):
    """镜像 OpenAI 兼容的用例：Comfy Router 只填地址仍是已填写，不是可用。"""
    agent = make_agent(db)
    db.save_generation_service('image', {
        'protocol': 'comfy_router', 'base_url': 'http://router', 'model': 'provider/model',
    })
    session = {'source': 'chat', 'options': json.dumps({'image_gen': True})}
    handlers, schemas = names(agent, session, {}, tmp_path)
    assert not {'generate_image', 'image_status'} & handlers
    assert not {'generate_image', 'image_status'} & schemas

    db.save_generation_service('image', {'api_key': 'router-key'})
    handlers, _ = names(agent, session, {}, tmp_path)
    assert {'generate_image', 'image_status'} <= handlers


def test_generation_defaults_and_project_switch_writeback(db, tmp_path):
    tm = TaskManager(db, make_agent(db).scheduler)
    assert tm.new_session_switches(str(tmp_path))['image_gen'] is False
    assert tm.new_session_switches(str(tmp_path))['video_gen'] is False
    db.insert_session('s_test', str(tmp_path), 'chat', options=json.dumps(tm.new_session_switches(str(tmp_path))))
    from mrouteagent.api import build_api
    # API round-trip is covered through the app fixture in the full suite.
    assert db.get_generation_service('image')['timeout_s'] == 300
    assert db.get_generation_service('video')['timeout_s'] == 1200
    db.save_generation_service('image', {'timeout_s': 17})
    db.save_generation_service('video', {'timeout_s': 19})
    assert db.get_generation_service('image')['timeout_s'] == 17
    assert db.get_generation_service('video')['timeout_s'] == 19


def test_session_settings_store_and_project_writeback(client, tmp_path):
    work = tmp_path / 'work'
    work.mkdir()
    sid = client.post('/api/sessions', json={'cwd': str(work)}).json()['id']
    assert client.put(f'/api/sessions/{sid}', json={'image_gen': True, 'video_gen': True}).status_code == 200
    opts = client.get(f'/api/sessions/{sid}').json()['options']
    assert opts['image_gen'] is True and opts['video_gen'] is True
    defaults = client.get('/api/sessions/defaults', params={'cwd': str(work)}).json()
    assert defaults['image_gen'] is True and defaults['video_gen'] is True
