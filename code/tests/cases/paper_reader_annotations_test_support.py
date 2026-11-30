"""Shared test fixtures for paper reader annotations."""



def selector(version='v1'):
    return dict(paper_id='paper_fixture', attachment_id='attachment_fixture', attachment_version=version)


def batch(operation='op1', revision='0', version='v1'):
    return dict(**selector(version), operation_id=operation, expected_revision=revision,
                format='zotero-reader-v1', upserts=[dict(id='NOTE0001', type='note', comment='keep', position=dict(pageIndex=0, rects=[[1, 2, 3, 4]]))], deletes=[])
