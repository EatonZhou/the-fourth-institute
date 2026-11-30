"""Shared test fixtures for paper figures audit regressions."""

import json
import random
from types import SimpleNamespace
from PIL import Image
import pytest
from management_portal.features.paper import figure_extraction as paper_figure_extraction, figure_jobs as paper_figure_jobs, figures as paper_figures


def noisy_image(seed=1):
    return Image.frombytes('RGB', (240, 180), random.Random(seed).randbytes(240 * 180 * 3))


@pytest.fixture
def extraction(tmp_path, monkeypatch):
    monkeypatch.setattr(paper_figure_extraction, '_poppler_command', lambda name: name)
    paper = {'id': 'paper_0123456789ab', '_store_root': str(tmp_path)}
    directory = tmp_path / 'figures'
    extracted = directory / 'extracted'
    extracted.mkdir(parents=True)
    source = tmp_path / 'paper.pdf'
    source.write_bytes(b'%PDF-fixture')
    image = extracted / 'fig-001.png'
    with noisy_image() as content:
        content.save(image)
    path = directory / 'figures.json'
    prior = {
        'figure_id': 'fig-001', 'paper_id': paper['id'], 'index': 1,
        'label': 'Figure 2', 'caption': 'Figure 2: A measured signal.', 'page': 1,
        'image_rel_path': str(image.relative_to(tmp_path)),
        'extraction_mode': 'caption_region_crop',
        'width': 240, 'height': 180, 'size_bytes': image.stat().st_size,
        'explanation': 'Explanation for Figure 2 only.', 'explanation_status': 'done',
        'explanation_invocation': {'schema': 'receipt-fixture', 'input_message_id': 'original-input'},
        'explanation_usage': {'total_tokens': 17},
        'generated': [{'generated_id': 'generated-existing', 'request': 'redraw Figure 2'}],
        'created_by': 'original-owner', 'created_at': 1,
    }
    path.write_text(json.dumps([prior]))
    monkeypatch.setattr(paper_figures, '_paper_by_id', lambda identifier: paper)
    monkeypatch.setattr(paper_figure_jobs, '_paper_by_id', paper_figures._paper_by_id)
    monkeypatch.setattr(paper_figures, '_local_pdf_for_paper', lambda value: source)
    monkeypatch.setattr(paper_figures, '_figures_dir', lambda value: directory)
    monkeypatch.setattr(paper_figures, '_figures_json_path', lambda value: path)
    monkeypatch.setattr(paper_figures, '_notify_paper_projection', lambda *args, **kwargs: None)
    captions = [{'number': '1', 'page': 1, 'caption': 'Figure 1: A different signal.'},
                {'number': '2', 'page': 1, 'caption': prior['caption']}]
    monkeypatch.setattr(paper_figures, '_extract_figure_caption_blocks', lambda pdf: captions)
    monkeypatch.setattr(paper_figures, '_prepare_figure_caption_blocks', lambda values: values)

    def render(pdf, page, prefix):
        page_path = prefix.with_suffix('.png')
        with noisy_image(12) as content:
            content.save(page_path)
        return page_path

    monkeypatch.setattr(paper_figures, '_render_pdf_page_png', render)
    monkeypatch.setattr(paper_figures, '_crop_figure_above_caption', lambda page, caption: page.copy())
    return SimpleNamespace(paper=paper, path=path, image=image, prior=prior, captions=captions,
                           directory=directory, root=tmp_path)
