# Registry

The registry provides centralized management of named resilience configurations. Multiple functions decorated with the same registry name share the same circuit breaker, rate limiter, and other stateful components.

## Concepts

Without a registry, each `@resilient()` call creates its own independent circuit breaker:

```python
# These have SEPARATE circuit breakers — one can be open while the other is closed
@resilient(circuit_breaker=CircuitBreakerConfig(failure_threshold=5))
def charge_card(): ...

@resilient(circuit_breaker=CircuitBreakerConfig(failure_threshold=5))
def refund_card(): ...
```

With a registry, they **share state**:

```python
registry = ResilienceRegistry()
registry.register("payment-api", ResilienceConfig(
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
))

# These SHARE the same circuit breaker
@registry.decorator("payment-api")
def charge_card(): ...

@registry.decorator("payment-api")
def refund_card(): ...

# If charge_card trips the circuit, refund_card is also blocked
```

## Usage

### Basic Registry

```python
from pyresilience import ResilienceRegistry, ResilienceConfig, RetryConfig, CircuitBreakerConfig

registry = ResilienceRegistry()

# Register named configurations
registry.register("payment-api", ResilienceConfig(
    retry=RetryConfig(max_attempts=3),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5, recovery_timeout=30),
))

registry.register("inventory-api", ResilienceConfig(
    retry=RetryConfig(max_attempts=2),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=3, recovery_timeout=60),
))

# Decorate functions
@registry.decorator("payment-api")
async def charge_card(amount: float) -> dict:
    return await payment_client.charge(amount)

@registry.decorator("payment-api")
async def refund_card(amount: float) -> dict:
    return await payment_client.refund(amount)

@registry.decorator("inventory-api")
async def check_stock(item_id: str) -> int:
    return await inventory_client.get_stock(item_id)
```

### Default Configuration

Set a default config for unregistered names:

```python
registry = ResilienceRegistry()
registry.set_default(ResilienceConfig(
    retry=RetryConfig(max_attempts=2),
    timeout=TimeoutConfig(seconds=10),
))

# Uses the default config since "analytics-api" isn't registered
@registry.decorator("analytics-api")
def track_event(event: dict) -> None:
    analytics_client.track(event)
```

### Querying the Registry

```python
# Get a specific config
config = registry.get("payment-api")

# Get config with fallback to default
config = registry.get_or_default("unknown-api")

# List all registered names
names = registry.names  # ["payment-api", "inventory-api"]

# Remove a config
registry.unregister("payment-api")

# Clear everything
registry.clear()
```

### Dynamic Registration

Register configs at application startup:

```python
# config.py
from pyresilience import ResilienceRegistry, ResilienceConfig, RetryConfig, CircuitBreakerConfig

registry = ResilienceRegistry()

def configure_resilience():
    """Call this at application startup."""
    registry.register("payment-api", ResilienceConfig(
        retry=RetryConfig(max_attempts=3),
        circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
    ))
    registry.register("user-api", ResilienceConfig(
        retry=RetryConfig(max_attempts=2),
        timeout=TimeoutConfig(seconds=5),
    ))
```

```python
# services.py
from config import registry

@registry.decorator("payment-api")
async def charge(amount: float) -> dict: ...

@registry.decorator("user-api")
async def get_user(user_id: int) -> dict: ...
```

```python
# main.py
from config import configure_resilience

configure_resilience()
# Now all decorated functions use the registered configs
```

## Shared State

The key benefit of the registry is **shared state**. Functions using the same registry name share:

- **Circuit breaker state** — if one function trips the circuit, all functions under the same name are blocked
- **Rate limiter tokens** — all functions share the same limits
- **Retry budget** — all functions draw on the same budget
- **Fallback cooldown** — a target that is cooling down is skipped by all functions
- **Bulkhead slots** — concurrent calls across all functions of one call style count toward the same limit

This models real-world dependencies: if the payment API is down, all payment operations should fail fast — not just the one that discovered the failure.

## Sync and Async

The registry handles both sync and async functions transparently:

```python
@registry.decorator("payment-api")
def sync_charge(amount: float) -> dict:
    return payment_client.charge(amount)

@registry.decorator("payment-api")
async def async_charge(amount: float) -> dict:
    return await payment_client.async_charge(amount)
```

Sync and async functions under one name share the circuit breaker, the rate limits, the retry budget and the fallback cooldown state: if `sync_charge` opens the circuit, `async_charge` is blocked too, and both count against the same rate limit.

!!! note
    Bulkhead slots and the result cache stay separate per call style. Sync functions share them with other sync functions, async functions with other async functions. Sharing a cache means sharing its `max_size` and `ttl`: every function keeps its own cached results, so two functions called with the same arguments never read each other's entries.

To share state between **processes** as well, add a `SharedStateConfig` to the registered config. See [Shared State](shared-state.md).
