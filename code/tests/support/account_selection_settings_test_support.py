"""Shared test fixtures for account selection settings."""



LUNA = 'gpt-5.6-luna'


SOL = 'gpt-6.1-sol'


def catalog(models, default, efforts=None, defaults=None):
    return dict(fresh=True, models=models, default_model=default,
                efforts_by_model=efforts or {}, default_efforts_by_model=defaults or {})
