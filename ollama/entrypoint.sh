#!/bin/bash
# Start Ollama server in background
/bin/ollama serve &
pid=$!

# Wait for server to wake up
sleep 5

echo "Pulling qwen2.5:7b model (best function calling support)..."
ollama pull qwen2.5:7b

# Keep the container alive by waiting on the original process
wait $pid