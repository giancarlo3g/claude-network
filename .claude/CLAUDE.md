# EVPN Intent-Based Configuration Project

An AI-powered network automation system that uses natural language intents to configure EVPN services on Nokia SRLinux devices. The project combines Ollama LLM, Google Generative AI SDK, and network automation tools to enable intent-based networking.

## Tech Stack

- **Language**: Python 3.11+
- **Package Manager**: UV (fast Python package installer)
- **LLM Framework**: Ollama (local inference) + Google Generative AI SDK
- **Network Automation**: pygnmi, ncclient
- **Containerization**: Docker, Containerlab
- **Network OS**: Nokia SRLinux
- **Configuration Protocol**: gNMI (primary), NETCONF (fallback)
- **Data Format**: YANG models, JSON, YAML

## Project Structure

```
evpn-intent-automation/
├── containerlab/
│   ├── topology.yml              # Containerlab topology definition
│   └── configs/                  # Initial device configurations
├── ollama/
│   ├── docker-compose.yml        # Ollama service definition
│   └── Modelfile                 # Custom model configuration (if needed)
├── python-agent/
│   ├── pyproject.toml            # UV project configuration
│   ├── uv.lock                   # Dependency lock file
│   ├── .python-version           # Python version specification
│   ├── src/
│   │   ├── agent.py              # Main AI agent orchestrator
│   │   ├── gnmi_client.py        # gNMI client implementation
│   │   ├── netconf_client.py     # NETCONF client implementation
│   │   ├── intent_parser.py      # Natural language intent parser
│   │   ├── evpn_templates.py     # EVPN configuration templates
│   │   ├── validator.py          # Pre/post deployment validation
│   │   └── models/
│   │       ├── intent_schema.py  # Intent data models
│   │       └── evpn_schema.py    # EVPN configuration models
│   ├── prompts/
│   │   ├── system_prompt.txt     # System prompt for LLM
│   │   └── examples.json         # Few-shot examples for intent parsing
│   └── tests/
│       ├── test_intent_parser.py
│       └── test_gnmi_client.py
├── docs/
│   ├── architecture.md           # Detailed architecture documentation
│   ├── evpn-examples.md          # EVPN configuration examples
│   └── troubleshooting.md        # Common issues and solutions
├── .env.example                  # Environment variables template
└── README.md                     # Project setup and usage
```

## Architecture & Patterns

### System Architecture

```
┌─────────────┐
│  User Intent │ (Natural Language)
└──────┬──────┘
       │
       ▼
┌─────────────────┐
│   LLM Agent     │ (Ollama + Gemma/Qwen)
│  - Intent Parse │
│  - Config Gen   │
└──────┬──────────┘
       │
       ▼
┌─────────────────┐
│  Configuration  │
│    Validator    │
└──────┬──────────┘
       │
       ▼
┌─────────────────┐
│  gNMI/NETCONF   │
│     Client      │
└──────┬──────────┘
       │
       ▼
┌─────────────────────────┐
│  Nokia SRLinux Devices  │
│  (Containerlab)         │
└─────────────────────────┘
```

### Design Patterns

- **Strategy Pattern**: Different configuration protocols (gNMI, NETCONF)
- **Template Pattern**: EVPN configuration generation
- **Chain of Responsibility**: Intent parsing and validation pipeline
- **Factory Pattern**: Configuration object creation based on intent type
- **Observer Pattern**: Configuration state monitoring and validation

### AI Agent Workflow

1. **Intent Reception**: User provides natural language intent
2. **Context Building**: Retrieve current network state and topology
3. **LLM Processing**: Parse intent and generate configuration plan
4. **Validation**: Pre-deployment syntax and semantic checks
5. **Deployment**: Apply configuration via gNMI/NETCONF
6. **Verification**: Post-deployment state validation
7. **Feedback**: Confirm success or provide error details

## Coding Standards & Style

### Naming Conventions
- **Files**: `snake_case.py` for Python modules
- **Classes**: `PascalCase` (e.g., `GnmiClient`, `IntentParser`)
- **Functions/Methods**: `snake_case` (e.g., `parse_intent`, `configure_evpn`)
- **Variables**: `snake_case` (e.g., `device_config`, `vni_id`)
- **Constants**: `UPPER_SNAKE_CASE` (e.g., `DEFAULT_TIMEOUT`, `MAX_RETRIES`)
- **Private methods**: Prefix with `_` (e.g., `_validate_vni`)

### Code Style
- Use `ruff` for linting and formatting
- Type hints required for all function signatures
- Maximum line length: 100 characters
- Docstrings: Google style for all public functions/classes
- Use Pydantic for data validation and models
- Async/await for I/O operations (gNMI, LLM calls)

### Git Conventions
- **Branch naming**: 
  - `feature/intent-parser`
  - `fix/gnmi-timeout`
  - `docs/architecture-update`
- **Commit messages**: Conventional Commits format
  - `feat: add EVPN L3VPN intent support`
  - `fix: resolve gNMI connection timeout`
  - `docs: update architecture diagrams`
  - `refactor: simplify intent parser logic`

## Domain-Specific Terminology

### Network Terms
- **EVPN**: Ethernet VPN - control plane for L2/L3 VPN services using BGP
- **VXLAN**: Virtual Extensible LAN - network virtualization technology
- **VNI**: VXLAN Network Identifier - unique identifier for VXLAN segment
- **RT/RD**: Route Target/Route Distinguisher - BGP EVPN attributes
- **IRB**: Integrated Routing and Bridging - L3 gateway in VXLAN network
- **VTEP**: VXLAN Tunnel Endpoint - device that encapsulates/decapsulates VXLAN

### Protocol Terms
- **gNMI**: gRPC Network Management Interface - protocol for network management
- **NETCONF**: Network Configuration Protocol - XML-based configuration protocol
- **YANG**: Yet Another Next Generation - data modeling language
- **gRPC**: Google Remote Procedure Call - high-performance RPC framework

### Intent Terms
- **Intent**: High-level user requirement (e.g., "connect two sites via L2VPN")
- **Configuration Artifact**: Low-level device configuration generated from intent
- **State Validation**: Verification that intent was successfully realized

## Common Commands

### Development
```bash
# Install UV (if not already installed)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Create virtual environment and install dependencies
cd python-agent
uv sync

# Activate virtual environment
source .venv/bin/activate  # Linux/Mac
# .venv\Scripts\activate   # Windows

# Run the agent
uv run python src/agent.py

# Run tests
uv run pytest

# Lint code
uv run ruff check .

# Format code
uv run ruff format .

# Type checking
uv run mypy src/
```

### Containerlab
```bash
# Deploy topology
sudo containerlab deploy -t containerlab/topology.yml

# Destroy topology
sudo containerlab destroy -t containerlab/topology.yml

# Inspect topology
sudo containerlab inspect -t containerlab/topology.yml

# Access device CLI
ssh admin@<container-ip>
```

### Ollama
```bash
# Start Ollama service
docker-compose -f ollama/docker-compose.yml up -d

# Pull model
docker exec -it ollama ollama pull gemma2:2b
# or
docker exec -it ollama ollama pull qwen2.5:3b

# Test model
docker exec -it ollama ollama run gemma2:2b "Explain EVPN in one sentence"

# Stop Ollama
docker-compose -f ollama/docker-compose.yml down
```

### Database
```bash
# Not applicable for this project (stateless design)
# Future: May add database for intent history tracking
```

### Deployment
```bash
# Build and start all services
./scripts/start_all.sh

# Run end-to-end test
./scripts/e2e_test.sh

# Stop all services
./scripts/stop_all.sh
```

## Important Files & Their Purposes

- `containerlab/topology.yml`: Defines SRLinux network topology
- `ollama/docker-compose.yml`: Ollama service configuration
- `python-agent/pyproject.toml`: Python dependencies and project metadata
- `src/agent.py`: Main entry point for AI agent
- `src/intent_parser.py`: Converts natural language to structured intent
- `src/evpn_templates.py`: Jinja2 templates for EVPN configurations
- `src/gnmi_client.py`: gNMI protocol implementation
- `prompts/system_prompt.txt`: Instructions for LLM behavior
- `prompts/examples.json`: Few-shot examples for intent parsing

## Implementation Phases

### Phase 1: Foundation (Week 1-2)
**Status**: 🔲 Not Started

- [ ] Set up Containerlab topology with 2 SRLinux nodes
- [ ] Deploy Ollama with docker-compose
- [ ] Create UV-based Python project structure
- [ ] Test basic connectivity (ping, SSH)
- [ ] Verify gNMI/NETCONF access to devices

### Phase 2: Basic Automation (Week 3-4)
**Status**: 🔲 Not Started

- [ ] Implement gNMI client for SRLinux
- [ ] Create EVPN configuration templates (L2VPN first)
- [ ] Build configuration validators
- [ ] Test manual configuration deployment
- [ ] Implement rollback mechanism

### Phase 3: AI Integration (Week 5-6)
**Status**: 🔲 Not Started

- [ ] Connect Ollama to Python agent
- [ ] Define intent schema and data models
- [ ] Implement intent parser with few-shot prompting
- [ ] Test basic intents: "Create L2VPN between devices"
- [ ] Add error handling and user feedback

### Phase 4: Enhancement (Week 7-8)
**Status**: 🔲 Not Started

- [ ] Add state validation (pre/post deployment)
- [ ] Implement L3VPN support
- [ ] Add configuration drift detection
- [ ] Create MCP server for SRLinux devices
- [ ] Performance optimization

## Guidelines for AI Agents

### When Making Changes
1. Always run tests after making changes: `uv run pytest`
2. Update type hints when modifying function signatures
3. Follow SRLinux YANG models exactly (no custom attributes)
4. Validate configurations before deployment
5. Add logging for all network operations
6. Update documentation for new intent types

### What NOT to Do
- Don't modify device configurations without validation
- Don't hardcode IP addresses, VNIs, or network parameters
- Don't skip error handling for network operations
- Don't remove existing rollback mechanisms
- Don't bypass the intent parser (always use structured intents)
- Don't commit sensitive data (credentials, API keys)

### Best Practices
- Use async/await for all gNMI/NETCONF operations
- Implement retries with exponential backoff for network calls
- Log all configuration changes with timestamps
- Validate YANG compliance before deployment
- Use Pydantic models for all data structures
- Write descriptive error messages for users

## Testing

### Test Structure
- Unit tests: `tests/test_*.py` (test individual functions)
- Integration tests: `tests/integration/` (test gNMI/NETCONF connectivity)
- E2E tests: `tests/e2e/` (test full intent-to-deployment workflow)

### Running Tests
```bash
# Run all tests
uv run pytest

# Run specific test file
uv run pytest tests/test_intent_parser.py

# Run with coverage
uv run pytest --cov=src --cov-report=html

# Run integration tests (requires running Containerlab)
uv run pytest tests/integration/ -v
```

### Test Coverage Goals
- Target: 80% coverage for core modules
- Required: 100% coverage for `intent_parser.py` and `validator.py`
- Optional: Integration tests for gNMI/NETCONF (may be flaky)

## Environment Variables

Key environment variables (see `.env.example`):

```bash
# Ollama Configuration
OLLAMA_HOST=http://localhost:11434
OLLAMA_MODEL=gemma2:2b

# SRLinux Devices
SRLINUX_NODE1_HOST=clab-evpn-node1
SRLINUX_NODE1_PORT=57400
SRLINUX_NODE2_HOST=clab-evpn-node2
SRLINUX_NODE2_PORT=57400

# Credentials
DEVICE_USERNAME=admin
DEVICE_PASSWORD=NokiaSrl1!

# gNMI Configuration
GNMI_TIMEOUT=30
GNMI_SKIP_VERIFY=true

# Logging
LOG_LEVEL=INFO
LOG_FORMAT=json
```

## External Integrations

- **Ollama**: Local LLM inference engine
  - API: REST API on port 11434
  - Models: gemma2:2b, qwen2.5:3b, llama3.2:3b
  
- **Nokia SRLinux**: Network operating system
  - Management: gNMI (port 57400), NETCONF (port 830)
  - YANG models: SR Linux 24.x schema
  
- **Containerlab**: Network topology emulation
  - CLI: `containerlab` command
  - Topology: YAML-based definitions

## MCP Server Configuration (Future)

### Planned MCP Servers

**SRLinux MCP Server**
- **Purpose**: Direct device interaction via MCP protocol
- **Capabilities**:
  - Read operational state
  - Execute show commands
  - Subscribe to telemetry streams
- **When to use**: For real-time state queries and monitoring
- **Installation**: TBD (Phase 4)

**File System MCP Server**
- **Purpose**: Access to configuration files and templates
- **Capabilities**:
  - Read EVPN templates
  - Write generated configurations
  - Version control integration
- **When to use**: For configuration generation and history tracking

## Known Issues & Workarounds

### Current Limitations
1. **Single-threaded deployment**: Configurations applied sequentially
   - **Workaround**: Use asyncio for parallel deployment (Phase 4)

2. **No state persistence**: Intents not stored between runs
   - **Workaround**: Manual logging, future database integration

3. **Limited error recovery**: Partial failures may require manual rollback
   - **Workaround**: Implement transactional configuration commits

### Containerlab Issues
- SRLinux containers may take 2-3 minutes to fully boot
- gNMI port may not be immediately available after startup
- **Workaround**: Add health checks and retry logic

### Ollama Issues
- First inference may be slow (model loading)
- Memory usage scales with model size
- **Workaround**: Keep Ollama running, use smaller models

## EVPN Use Cases

### Supported Intents (Phase 2-3)

1. **L2VPN (VXLAN)**
   - Intent: "Create a Layer 2 VPN between node1 and node2 for VLAN 100"
   - Config: VXLAN tunnel, VNI allocation, MAC-VRF

2. **L3VPN (IP-VPN)**
   - Intent: "Connect subnet 10.1.1.0/24 on node1 to 10.2.1.0/24 on node2"
   - Config: IP-VRF, IRB interfaces, BGP EVPN routes

3. **Multi-homing (Future)**
   - Intent: "Enable active-active multi-homing for server farm"
   - Config: ESI, LACP, EVPN Ethernet Segment

### Example Intent Formats

```json
{
  "intent_type": "evpn_l2vpn",
  "name": "customer-a-vlan100",
  "vlan_id": 100,
  "vni": 10100,
  "devices": ["node1", "node2"],
  "description": "Customer A production network"
}
```

## Additional Context

### Why This Tech Stack?

- **UV**: Fast dependency management, reproducible environments
- **Ollama**: Local inference (privacy, no API costs, fast)
- **gNMI**: Modern, streaming, more flexible than NETCONF
- **SRLinux**: Full BGP EVPN support, container-native, YANG-based
- **Containerlab**: Easy network topology testing without physical hardware

### Project Goals

1. **Simplify EVPN configuration**: Reduce 100+ line configs to single intents
2. **Reduce errors**: AI-validated configurations following best practices
3. **Enable self-service**: Network operators without deep EVPN expertise
4. **Accelerate deployment**: Minutes instead of hours for EVPN services

### Learning Resources

- [Nokia SRLinux Documentation](https://documentation.nokia.com/srlinux/)
- [gNMI Specification](https://github.com/openconfig/reference/blob/master/rpc/gnmi/gnmi-specification.md)
- [EVPN Fundamentals](https://datatracker.ietf.org/doc/html/rfc7432)
- [Containerlab Guide](https://containerlab.dev/)
- [Ollama Documentation](https://ollama.ai/docs)
- [Previous Agent project](../Gemma-local-agent-adk)

---

**Last Updated**: January 2026  
**Maintained By**: Network Automation Team  
**Project Status**: Planning Phase  
**Target Completion**: Q1 2026
