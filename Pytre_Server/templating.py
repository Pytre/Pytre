"""One Jinja2 environment shared by every route module, so what every page needs
(such as the app version shown in the sidebar, and the link to its repository) is registered once."""

from pathlib import Path
from typing import Any, cast

from fastapi.templating import Jinja2Templates

from Pytre_Core.about import full_version, HOMEPAGE_LINK

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

template_globals = cast(dict[str, Any], templates.env.globals)
template_globals["app_version"] = full_version()
template_globals["homepage_link"] = HOMEPAGE_LINK
