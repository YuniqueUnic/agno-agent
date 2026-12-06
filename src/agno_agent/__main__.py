"""Entrypoint for running Agno Agent (`python -m agno_agent`)."""

from __future__ import annotations

import logging
import sys

from dotenv import load_dotenv

from agno_agent.app import create_agent_os
from agno_agent.config import AppConfig, ConfigError


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    load_dotenv()

    try:
        config = AppConfig.from_env()
    except ConfigError as exc:
        logging.getLogger(__name__).error("%s", exc)
        sys.exit(2)

    agent_os = create_agent_os(config)
    app = agent_os.get_app()
    agent_os.serve(app=app, host=config.host, port=config.port)


if __name__ == "__main__":
    main()
