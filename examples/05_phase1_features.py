"""Read a registered agent and execution with their respective credentials."""

import os

from blocklog import BlocklogClient, BlocklogConfig


def main() -> None:
    agent_id = os.environ["BLOCKLOG_EXAMPLE_AGENT_ID"]
    execution_id = os.environ["BLOCKLOG_EXAMPLE_EXECUTION_ID"]
    registry_config = BlocklogConfig(
        api_key="", access_token=os.environ["BLOCKLOG_ACCESS_TOKEN"],
    )
    runtime_config = BlocklogConfig(
        api_key=os.environ["BLOCKLOG_API_KEY"], access_token="",
    )
    with BlocklogClient(registry_config) as registry:
        agent = registry.agents.get(agent_id)
        print(f"Registered agent {agent.id} ({agent.name})")
    with BlocklogClient(runtime_config) as runtime:
        execution = runtime.executions.get(execution_id)
        state = runtime.executions.runtime_status(execution_id)
        print(f"Execution {execution.execution_id} is {state['state']}")


if __name__ == "__main__":
    main()
