"""Capture uses real subprocesses with a tiny qemu-img protocol fake."""
import hashlib
import json
import os
from pathlib import Path
import uuid

import pytest
import agent
from test_agent import env


@pytest.fixture
def capture(env, monkeypatch, tmp_path):
    client, calls, state, conf, ceph = env
    images = ceph / 'images' / 'QEMU'
    images.mkdir(parents=True)
    monkeypatch.setattr(agent, 'IMAGES_DIR', Path('images'))
    executable = tmp_path / 'qemu-img'
    executable.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
p = Path(args[-1])
if args[0] == 'info':
    print(p.read_text())
elif args[0] == 'rebase':
    data = json.loads(p.read_text())
    data['backing-filename'] = args[args.index('-b') + 1]
    if '-u' not in args:
        data['merged'] = True
    p.write_text(json.dumps(data))
elif args[0] != 'check':
    sys.exit(1)
''')
    executable.chmod(0o755)
    monkeypatch.setenv('PATH', str(tmp_path) + os.pathsep + os.environ['PATH'])
    base = images / 'base.qcow2'
    base.write_text(json.dumps({'format': 'qcow2', 'virtual-size': 1048576}))
    project_id, node_id = str(uuid.uuid4()), str(uuid.uuid4())
    project = ceph / agent.STUDENTS_DIR / 'student42' / project_id
    disk = project / 'project-files' / 'qemu' / node_id / 'hda_disk.qcow2'
    disk.parent.mkdir(parents=True)
    disk.write_text(json.dumps({'format': 'qcow2', 'virtual-size': 1048576,
                               'backing-filename': '/opt/gns3/images/QEMU/base.qcow2'}))
    (project / 'lab.gns3').write_text(json.dumps({'topology': {'nodes': [
        {'name': 'R1', 'node_id': node_id, 'node_type': 'qemu'}]}}))
    body = dict(student_key='student42', project_id=project_id, node_name='R1',
                parent_file='base.qcow2', base_file='base.qcow2',
                base_sha256='sha256:' + hashlib.sha256(base.read_bytes()).hexdigest(),
                image_file='d-123456789abc.qcow2', max_bytes=100000)
    return client, body, images, disk, conf


def test_first_capture_and_no_overwrite(capture):
    client, body, images, disk, _ = capture
    original = disk.read_bytes()
    response = client.post('/images/capture', json=body)
    assert response.status_code == 200, response.text
    image = images / body['image_file']
    assert json.loads(image.read_text())['backing-filename'] == 'base.qcow2'
    assert image.stat().st_mode & 0o777 == 0o444
    assert image.with_suffix('.qcow2.md5sum').read_text() == hashlib.md5(image.read_bytes()).hexdigest()
    assert response.json()['sha256'] == 'sha256:' + hashlib.sha256(image.read_bytes()).hexdigest()
    assert disk.read_bytes() == original
    assert not list(images.glob('.*.part'))
    assert client.post('/images/capture', json=body).json()['detail']['code'] == 'IMAGE_EXISTS'


def test_repeat_merges_parent_safely(capture):
    client, body, images, disk, _ = capture
    parent = 'd-000000000000.qcow2'
    (images / parent).write_text(json.dumps({'format': 'qcow2', 'virtual-size': 1048576,
                                           'backing-filename': 'base.qcow2'}))
    info = json.loads(disk.read_text())
    info['backing-filename'] = '/opt/gns3/images/QEMU/' + parent
    disk.write_text(json.dumps(info))
    response = client.post('/images/capture', json={**body, 'parent_file': parent})
    assert response.status_code == 200, response.text
    assert json.loads((images / body['image_file']).read_text())['merged']


@pytest.mark.parametrize('change,code', [
    ({'base_sha256': 'sha256:' + '0' * 64}, 'CAPTURE_BASE_MISMATCH'),
    ({'max_bytes': 1}, 'CAPTURE_TOO_LARGE'),
    ({'node_name': 'absent'}, 'CAPTURE_NODE_MISSING'),
    ({'parent_file': 'wrong.qcow2'}, 'CAPTURE_BASE_MISMATCH'),
])
def test_capture_rejections(capture, change, code):
    client, body, images, _, _ = capture
    response = client.post('/images/capture', json={**body, **change})
    assert response.json()['detail']['code'] == code, response.text
    assert not (images / body['image_file']).exists()
    assert not list(images.glob('.*.part'))


def test_busy_directory_even_with_stopped_ct(capture):
    client, body, _, disk, conf = capture
    student = disk.parents[4]
    (conf / '2201.conf').write_text(f'mp1: {student},mp=/opt/gns3/projects\n')
    response = client.post('/images/capture', json=body)
    assert response.json()['detail']['code'] == 'STUDENT_DIR_BUSY', response.text


@pytest.mark.parametrize('directory', [False, True])
def test_no_symlink_components(capture, directory):
    client, body, _, disk, _ = capture
    if directory:
        original = disk.parent
        moved = original.with_name('moved')
    else:
        original = disk
        moved = disk.with_name('moved.qcow2')
    original.rename(moved)
    original.symlink_to(moved, target_is_directory=directory)
    response = client.post('/images/capture', json=body)
    assert response.json()['detail']['code'] == 'CAPTURE_PATH_UNSAFE', response.text


@pytest.mark.parametrize('change', [{'max_bytes': True}, {'parent_file': '../base.qcow2'},
                                   {'image_file': 'd-123456789abc.qcow2\n'}, {'extra': 1}])
def test_capture_strict_model(capture, change):
    client, body, *_ = capture
    assert client.post('/images/capture', json={**body, **change}).status_code == 422


def test_disk_backing_must_match_expected_parent(capture):
    client, body, images, disk, _ = capture
    info = json.loads(disk.read_text())
    info['backing-filename'] = '/etc/passwd'
    disk.write_text(json.dumps(info))
    response = client.post('/images/capture', json=body)
    assert response.json()['detail']['code'] == 'CAPTURE_BASE_MISMATCH'
    assert not list(images.glob('d-*.qcow2'))


def test_capture_and_mount_share_student_lock(capture):
    client, body, *_ = capture
    with agent.student_lock(body['student_key']):
        response = client.put('/slots/2201/mounts', json={'student_key': body['student_key']})
        assert response.json()['detail']['code'] == 'STUDENT_DIR_BUSY'
        assert client.post('/images/capture', json=body).json()['detail']['code'] == 'STUDENT_DIR_BUSY'


def test_capture_timeout_cleans_owned_temporary_files(capture, monkeypatch):
    client, body, images, *_ = capture
    executable = Path(agent.shutil.which('qemu-img'))
    executable.write_text(executable.read_text().replace("elif args[0] == 'rebase':",
        "elif args[0] == 'rebase':\n    import time; time.sleep(2)"))
    monkeypatch.setattr(agent, 'CAPTURE_TIMEOUT', 0.2)
    response = client.post('/images/capture', json=body)
    assert response.json()['detail']['code'] == 'TIMEOUT', response.text
    assert not list(images.glob('.*.part'))


def test_cleanup_stale_parts_skips_active_operations(capture):
    _, body, images, *_ = capture
    stale = images / ('.' + body['image_file'] + '.part')
    stale.write_bytes(b'incomplete')
    os.utime(stale, (1, 1))
    with agent.student_lock('capture-' + body['image_file'][:-6]):
        agent.cleanup_capture_parts()
        assert stale.exists()
    agent.cleanup_capture_parts()
    assert not stale.exists()


def test_capture_requires_config_directory(capture, monkeypatch):
    client, body, images, _, conf = capture
    monkeypatch.setattr(agent, 'CONF_DIR', conf / 'offline')
    assert client.post('/images/capture', json=body).status_code == 503
    assert not (images / body['image_file']).exists()


@pytest.mark.parametrize('project', [[], {'topology': None}, {'topology': {'nodes': [None]}}])
def test_bad_project_metadata(capture, project):
    client, body, _, disk, _ = capture
    (disk.parents[3] / 'lab.gns3').write_text(json.dumps(project))
    assert client.post('/images/capture', json=body).status_code == 422


def test_cleanup_respects_remote_capture(capture, monkeypatch, tmp_path):
    _, body, images, *_ = capture
    part = images / ('.' + body['image_file'] + '.part')
    part.touch()
    os.utime(part, (1, 1))
    with agent.capture_lock(images, body['image_file'][:-6]):
        monkeypatch.setattr(agent, 'LOCK_DIR', tmp_path / 'other-host')
        agent.cleanup_capture_parts()
        assert part.exists()


def test_retry_after_failed_image_link(capture, monkeypatch):
    client, body, images, *_ = capture
    link = os.link

    def fail_image(src, dst):
        if dst.name == body['image_file']:
            raise OSError('storage unavailable')
        link(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, 'link', fail_image)
        assert client.post('/images/capture', json=body).status_code == 503
    assert not (images / (body['image_file'] + '.md5sum')).exists()
    assert client.post('/images/capture', json=body).status_code == 200
