from google.adk.agents.llm_agent import Agent
from datetime import datetime
import requests
import asyncio
from google.adk.agents import Agent
from google.adk.models.lite_llm import LiteLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

# Create the agent with Ollama Gemma model
root_agent = Agent(
    model=LiteLlm(model='ollama_chat/qwen2.5:7b', api_base="http://localhost:11434"),
    name='InfoAgent',
    description='A helpful assistant for user questions.',
    instruction='Answer user questions to the best of your knowledge',
    tools=[]
)

# --- Main Execution Function ---
# This function runs the agent using the official ADK pattern

# --- PRODUCTION VERSION: Get Final Response Only ---
async def get_response(user_query: str, app_name: str = "InfoAgent", user_id: str = "user_1"):
    """
    Production-ready function that returns only the final response.
    No debug output, no pipeline details - just the answer.

    Args:
        user_query: The user's question or request
        app_name: Application name for session management
        user_id: User identifier for session management

    Returns:
        str: The final response from the agent
    """
    # Create session service and runner
    session_service = InMemorySessionService()
    runner = Runner(
        agent=root_agent,
        app_name=app_name,
        session_service=session_service
    )

    # Create a new session
    session = await session_service.create_session(
        app_name=app_name,
        user_id=user_id
    )

    # Create user message
    user_message = types.Content(
        role='user',
        parts=[types.Part(text=user_query)]
    )

    # Run the agent and extract final response
    final_response_text = ""

    async for event in runner.run_async(
        user_id=user_id,
        session_id=session.id,
        new_message=user_message
    ):
        if event.is_final_response():
            if event.content and event.content.parts:
                final_response_text = event.content.parts[0].text

    return final_response_text


# --- DEVELOPMENT VERSION: Full Pipeline with Debug Output ---
async def run_agent_async(user_query: str, app_name: str = "InfoAgent", user_id: str = "user_1"):
    """
    Development version with full pipeline visibility and debug output.
    Use this for testing and debugging.

    Args:
        user_query: The user's question or request
        app_name: Application name for session management
        user_id: User identifier for session management

    Returns:
        str: The final response from the agent
    """
    print("\n" + "="*80)
    print("GOOGLE ADK AGENT - LOCAL EXECUTION")
    print("="*80)
    print(f"\nUser Query: {user_query}")
    print(f"App Name: {app_name}")
    print(f"User ID: {user_id}")
    print("\n" + "-"*80)

    # Create session service and runner
    session_service = InMemorySessionService()
    runner = Runner(
        agent=root_agent,
        app_name=app_name,
        session_service=session_service
    )

    # Create a new session for this run
    session = await session_service.create_session(
        app_name=app_name,
        user_id=user_id
    )

    print(f"\n[Session Created: {session.id}]")

    # Create user message
    user_message = types.Content(
        role='user',
        parts=[types.Part(text=user_query)]
    )

    # Run the agent pipeline using the official ADK pattern
    final_response_text = ""

    print("\n[Starting Agent Pipeline]\n")

    async for event in runner.run_async(
        user_id=user_id,
        session_id=session.id,
        new_message=user_message
    ):
        # Print event information for debugging
        if event.author:
            print(f"[Event from: {event.author}]")

        # Print tool calls if any
        if event.content and event.content.parts:
            for part in event.content.parts:
                if hasattr(part, 'function_call') and part.function_call:
                    print(f"  🔧 Tool Call: {part.function_call.name}")
                elif hasattr(part, 'function_response') and part.function_response:
                    print(f"  ✅ Tool Result: {part.function_response.name}")

        # Check if this is the final response
        if event.is_final_response():
            if event.content and event.content.parts:
                final_response_text = event.content.parts[0].text
                print(f"\n[Final Response]:")
                print(f"{final_response_text}")

    print("\n" + "="*80)
    print("EXECUTION COMPLETE")
    print("="*80)

    return final_response_text


# --- Synchronous Wrappers ---
def get_final_response(user_query: str, app_name: str = "InfoAgent", user_id: str = "user_1"):
    """
    PRODUCTION: Get only the final response - no debug output.
    Use this in production environments.

    Args:
        user_query: The user's question or request
        app_name: Application name for session management
        user_id: User identifier for session management

    Returns:
        str: The final response from the agent
    """
    return asyncio.run(get_response(user_query, app_name, user_id))


def run_agent(user_query: str, app_name: str = "InfoAgent", user_id: str = "user_1"):
    """
    DEVELOPMENT: Run agent with full pipeline visibility.
    Use this for testing and debugging.

    Args:
        user_query: The user's question or request
        app_name: Application name for session management
        user_id: User identifier for session management

    Returns:
        str: The final response from the agent
    """
    return asyncio.run(run_agent_async(user_query, app_name, user_id))


# --- Main Execution ---
if __name__ == "__main__":
    query = input("\n💬 You: ")

    # PRODUCTION MODE: Only final response
    print("\n🤖 Agent is thinking...\n")
    response = get_final_response(query)
    print(f"✅ {response}")

    # DEVELOPMENT MODE: Uncomment below to see full pipeline
    # response = run_agent(query)
