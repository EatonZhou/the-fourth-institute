"""Search surfaces shared by the resource catalog and application targets."""
# The resource catalog's surfaces (Knowledge, Skill, Repo, Article, Experiment).
RESOURCE_SCOPES = ("knowledge", "skill", "repo", "article", "experiment")
SEARCH_SURFACES = (*RESOURCE_SCOPES, "paper", "wall")
