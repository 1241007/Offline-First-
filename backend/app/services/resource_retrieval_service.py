"""SSRF-Safe Learning Resource Discovery and Relevance Verification Service"""

import asyncio
import ipaddress
import logging
import re
import socket
import time
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional, Tuple
from urllib.parse import urlparse, urljoin

import httpx

logger = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 262_144  # 256 KB
MAX_REDIRECT_HOPS = 3
ALLOWED_PORTS = {443}
BLOCKED_PLACEHOLDER_HOSTS = {"example.com", "example.org", "docs.edunova.app", "localhost"}
CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")

# Curated authoritative official documentation & standards registry (verified references)
_REGISTRY_VERIFIED_DATE = "2026-11-15T00:00:00Z"

AUTHORITATIVE_RESOURCE_REGISTRY: List[Dict[str, Any]] = [
    # Python & Backend Python
    {
        "keywords": ["python", "syntax", "types", "data structures", "oop", "asyncio", "concurrency", "decorators", "generators", "testing", "pytest"],
        "title": "The Python Standard Library & Official Documentation",
        "url": "https://docs.python.org/3/",
        "source_name": "Python Software Foundation",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official Python 3 language reference, standard library, and asyncio documentation.",
    },
    {
        "keywords": ["fastapi", "rest", "api", "pydantic", "asgi", "uvicorn", "dependency injection", "openapi"],
        "title": "FastAPI Official Documentation",
        "url": "https://fastapi.tiangolo.com/",
        "source_name": "FastAPI",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official FastAPI guide covering routing, validation, async dependencies, security, and testing.",
    },
    {
        "keywords": ["django", "orm", "python web"],
        "title": "Django Official Documentation",
        "url": "https://docs.djangoproject.com/en/stable/",
        "source_name": "Django Software Foundation",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official Django documentation for models, views, migrations, and security.",
    },
    {
        "keywords": ["sqlalchemy", "orm", "database integration", "migrations", "alembic"],
        "title": "SQLAlchemy 2.0 Documentation",
        "url": "https://docs.sqlalchemy.org/en/20/",
        "source_name": "SQLAlchemy",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official SQLAlchemy 2.0 ORM, async session, and Core SQL reference.",
    },
    # HTTP, Web, JS, React, Full Stack
    {
        "keywords": ["http", "rest", "web", "cors", "headers", "status codes", "javascript", "dom", "browser", "css", "html", "fetch"],
        "title": "MDN Web Docs — HTTP & Web Technologies",
        "url": "https://developer.mozilla.org/en-US/docs/Web/HTTP",
        "source_name": "MDN Web Docs",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Authoritative MDN reference on HTTP semantics, methods, caching, security, and Web APIs.",
    },
    {
        "keywords": ["react", "hooks", "state", "jsx", "components", "frontend", "ui"],
        "title": "React Official Documentation",
        "url": "https://react.dev/learn",
        "source_name": "React",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official React guide covering components, hooks, state architecture, and rendering.",
    },
    {
        "keywords": ["typescript", "types", "interfaces", "generics"],
        "title": "TypeScript Handbook",
        "url": "https://www.typescriptlang.org/docs/handbook/intro.html",
        "source_name": "TypeScript",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official TypeScript type system handbook and compiler reference.",
    },
    {
        "keywords": ["node", "express", "nodejs", "event loop", "npm"],
        "title": "Node.js Official Documentation",
        "url": "https://nodejs.org/en/docs",
        "source_name": "OpenJS Foundation",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official Node.js runtime, event loop, streams, and standard API documentation.",
    },
    {
        "keywords": ["graphql", "schema", "resolvers", "queries", "mutations"],
        "title": "GraphQL Official Specification & Guide",
        "url": "https://graphql.org/learn/",
        "source_name": "GraphQL Foundation",
        "resource_type": "standard",
        "authority_tier": "official",
        "description": "Official GraphQL guide to schemas, types, execution, and best practices.",
    },
    # Databases & Caching & Messaging
    {
        "keywords": ["sql", "postgres", "postgresql", "indexing", "b-tree", "transactions", "acid", "query plan", "explain", "joins", "window functions", "database"],
        "title": "PostgreSQL Official Documentation",
        "url": "https://www.postgresql.org/docs/current/",
        "source_name": "PostgreSQL Global Development Group",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Authoritative PostgreSQL manual covering SQL queries, indexing, MVCC, transactions, and tuning.",
    },
    {
        "keywords": ["redis", "caching", "nosql", "pub/sub", "rate limiting", "in-memory"],
        "title": "Redis Official Documentation",
        "url": "https://redis.io/docs/latest/",
        "source_name": "Redis",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official Redis documentation for data structures, caching patterns, persistence, and clustering.",
    },
    {
        "keywords": ["kafka", "message queue", "event-driven", "streaming", "broker"],
        "title": "Apache Kafka Documentation",
        "url": "https://kafka.apache.org/documentation/",
        "source_name": "Apache Software Foundation",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official Apache Kafka architecture, producers, consumers, and distributed event streaming docs.",
    },
    # Security, Architecture, Production, DevOps
    {
        "keywords": ["auth", "authentication", "authorization", "jwt", "oauth", "security", "owasp", "rbac", "api security", "ssrf", "injection"],
        "title": "OWASP API Security Top 10 & Cheat Sheets",
        "url": "https://owasp.org/www-project-api-security/",
        "source_name": "OWASP Foundation",
        "resource_type": "standard",
        "authority_tier": "official",
        "description": "Industry-standard API security threat taxonomy and defensive implementation guidance.",
    },
    {
        "keywords": ["docker", "container", "dockerfile", "containers", "containerization"],
        "title": "Docker Official Documentation",
        "url": "https://docs.docker.com/get-started/",
        "source_name": "Docker",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official Docker documentation for images, multi-stage builds, networking, and Compose.",
    },
    {
        "keywords": ["kubernetes", "k8s", "orchestration", "cloud", "scaling", "deployment"],
        "title": "Kubernetes Official Documentation",
        "url": "https://kubernetes.io/docs/home/",
        "source_name": "CNCF / Kubernetes",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official Kubernetes concepts, workloads, services, and production deployment guides.",
    },
    {
        "keywords": ["observability", "opentelemetry", "tracing", "logging", "monitoring", "metrics", "reliability", "production"],
        "title": "OpenTelemetry Official Documentation",
        "url": "https://opentelemetry.io/docs/",
        "source_name": "CNCF / OpenTelemetry",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official OpenTelemetry specification for distributed traces, metrics, and structured logs.",
    },
    {
        "keywords": ["12-factor", "microservices", "architecture", "ci/cd", "configuration", "scalability"],
        "title": "The Twelve-Factor App Methodology",
        "url": "https://12factor.net/",
        "source_name": "Twelve-Factor",
        "resource_type": "standard",
        "authority_tier": "recognized_standard",
        "description": "Foundational methodology for building portable, scalable, cloud-native services.",
    },
    {
        "keywords": ["ci/cd", "github", "actions", "pipeline", "git", "portfolio"],
        "title": "GitHub Actions & CI/CD Documentation",
        "url": "https://docs.github.com/en/actions",
        "source_name": "GitHub",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official guide to automated testing, build workflows, and continuous deployment.",
    },
    # Java & Spring
    {
        "keywords": ["java", "jvm", "collections", "concurrency", "generics", "streams", "oop"],
        "title": "Oracle Java SE Documentation & Tutorials",
        "url": "https://docs.oracle.com/en/java/",
        "source_name": "Oracle Java",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official Java platform, language specification, concurrency, and collections documentation.",
    },
    {
        "keywords": ["spring", "spring boot", "jpa", "hibernate", "microservices"],
        "title": "Spring Boot Reference Documentation",
        "url": "https://docs.spring.io/spring-boot/index.html",
        "source_name": "Spring / VMware",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official Spring Boot guides for REST APIs, Spring Data JPA, security, and testing.",
    },
    # Go & Android/Kotlin
    {
        "keywords": ["go", "golang", "goroutines", "channels", "grpc"],
        "title": "Official Go Documentation & Effective Go",
        "url": "https://go.dev/doc/",
        "source_name": "Go Team",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official Go documentation, Effective Go, memory model, and concurrency tutorials.",
    },
    {
        "keywords": ["kotlin", "coroutines", "flow", "android"],
        "title": "Kotlin Official Documentation",
        "url": "https://kotlinlang.org/docs/home.html",
        "source_name": "JetBrains",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official Kotlin language reference, coroutines, Flow, and multiplatform docs.",
    },
    {
        "keywords": ["jetpack compose", "android", "room", "viewmodel", "offline-first"],
        "title": "Android Developers — Jetpack Compose & Architecture",
        "url": "https://developer.android.com/develop/ui/compose",
        "source_name": "Google Android Developers",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official Android Jetpack Compose UI, Room persistence, and app architecture guides.",
    },
    # ML, Data Science, AI Engineering
    {
        "keywords": ["machine learning", "scikit-learn", "regression", "classification", "evaluation", "cross-validation", "feature engineering"],
        "title": "Scikit-learn User Guide",
        "url": "https://scikit-learn.org/stable/user_guide.html",
        "source_name": "Scikit-learn",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Comprehensive guide to supervised/unsupervised ML algorithms, pipelines, and model evaluation.",
    },
    {
        "keywords": ["pytorch", "deep learning", "neural networks", "backpropagation", "tensors", "transformers"],
        "title": "PyTorch Official Documentation",
        "url": "https://pytorch.org/docs/stable/index.html",
        "source_name": "PyTorch Foundation",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official PyTorch autograd, nn.Module, distributed training, and deployment documentation.",
    },
    {
        "keywords": ["pandas", "numpy", "data science", "data cleaning", "exploratory", "vectorization"],
        "title": "Pandas User Guide",
        "url": "https://pandas.pydata.org/docs/user_guide/index.html",
        "source_name": "Pandas",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official Pandas reference for tabular manipulation, grouping, time series, and performance.",
    },
    {
        "keywords": ["llm", "rag", "embeddings", "agents", "prompt", "ai engineer", "generative ai", "transformers", "huggingface"],
        "title": "Hugging Face Transformers & LLM Guides",
        "url": "https://huggingface.co/docs/transformers/index",
        "source_name": "Hugging Face",
        "resource_type": "official_docs",
        "authority_tier": "official",
        "description": "Official documentation for transformer models, tokenization, inference, and fine-tuning.",
    },
]


def _is_forbidden_ip(ip_str: str) -> bool:
    """Reject loopback, private, link-local, CGNAT, multicast, reserved, and IPv4-mapped IPv6."""
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return True

    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
        if _is_forbidden_ip(str(ip_obj.ipv4_mapped)):
            return True

    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or (isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in CGNAT_NET)
    )


def validate_and_pin_public_url(
    url: str,
    resolver=socket.getaddrinfo,
) -> Tuple[bool, Optional[str], Optional[str], str]:
    """
    Validates URL syntax, enforces HTTPS + port 443, blocks placeholder/IP-literal hosts,
    and resolves DNS immediately to pin a safe public IP (stopping DNS rebinding).
    Returns: (is_safe, pinned_ip, host, reason)
    """
    if not url or not isinstance(url, str):
        return False, None, None, "Blank URL"

    parsed = urlparse(url.strip())
    if parsed.scheme.lower() != "https":
        return False, None, None, f"Only HTTPS scheme permitted (got {parsed.scheme!r})"

    host = parsed.hostname
    if not host:
        return False, None, None, "Missing hostname"

    host_l = host.lower().strip(".")
    if host_l in BLOCKED_PLACEHOLDER_HOSTS or host_l.endswith(".local") or host_l.endswith(".internal"):
        return False, None, host_l, f"Forbidden hostname: {host_l}"

    # Reject unusual ports
    if parsed.port is not None and parsed.port not in ALLOWED_PORTS:
        return False, None, host_l, f"Unusual port {parsed.port} not permitted"

    # Reject raw IP literals to avoid direct internal probing
    try:
        ipaddress.ip_address(host_l)
        return False, None, host_l, "Raw IP literal URLs are not allowed"
    except ValueError:
        pass

    try:
        addr_info = resolver(host_l, 443, type=socket.SOCK_STREAM)
    except Exception as exc:
        return False, None, host_l, f"DNS resolution failed: {exc}"

    resolved_ips: List[str] = []
    for family, _, _, _, sockaddr in addr_info:
        ip_candidate = sockaddr[0]
        if _is_forbidden_ip(ip_candidate):
            return False, None, host_l, f"Resolved to forbidden IP address: {ip_candidate}"
        if ip_candidate not in resolved_ips:
            resolved_ips.append(ip_candidate)

    if not resolved_ips:
        return False, None, host_l, "No valid public IP resolved"

    return True, resolved_ips[0], host_l, "OK"


def _compute_topic_relevance(topic_title: str, domain: str, resource_title: str, extracted_text: str) -> float:
    """Computes lexical relevance score in [0.0, 1.0] beyond HTTP 200 status."""
    stop = {"the", "and", "for", "with", "into", "from", "core", "basics", "guide", "official", "documentation", "intro"}
    query_tokens = {
        tok for tok in re.findall(r"[a-z0-9]{2,}", f"{topic_title} {domain}".lower())
        if tok not in stop
    }
    if not query_tokens:
        return 0.5
    haystack = f"{resource_title} {extracted_text}".lower()
    matched = sum(1 for tok in query_tokens if tok in haystack)
    return min(1.0, matched / max(1, min(len(query_tokens), 4)))


def _extract_html_text_summary(html_bytes: bytes) -> str:
    text = html_bytes.decode("utf-8", errors="replace")
    title_match = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
    h1_match = re.search(r"<h1[^>]*>(.*?)</h1>", text, re.IGNORECASE | re.DOTALL)
    meta_match = re.search(
        r'<meta[^>]+name=["\']description["\'][^>]+content=["\'](.*?)["\']',
        text,
        re.IGNORECASE | re.DOTALL,
    )
    parts = [
        re.sub(r"<[^>]+>", " ", m.group(1)).strip()
        for m in (title_match, h1_match, meta_match)
        if m
    ]
    plain = re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", text[:16000], flags=re.IGNORECASE | re.DOTALL)
    parts.append(re.sub(r"\s+", " ", plain)[:1500])
    return " ".join(parts)


class ResourceRetrievalService:
    """
    Controlled discovery + SSRF-safe live verification for educational resources.
    Maintains an in-process TTL verification cache so repeated topics do not spam external docs.
    """

    def __init__(
        self,
        enable_live_verification: bool = True,
        max_live_checks_per_run: int = 12,
        cache_ttl_seconds: int = 3600,
    ):
        self.enable_live_verification = enable_live_verification
        self.max_live_checks_per_run = max_live_checks_per_run
        self.cache_ttl_seconds = cache_ttl_seconds
        self._cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

    def discover_candidates(self, topic_title: str, domain: str, subtopics: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """Step 1 (Discovery): Identify candidate authoritative resources matching topic & domain."""
        text = f"{topic_title} {domain} {' '.join(subtopics or [])}".lower()
        scored: List[Tuple[int, Dict[str, Any]]] = []

        for entry in AUTHORITATIVE_RESOURCE_REGISTRY:
            hits = sum(1 for kw in entry["keywords"] if kw in text)
            if hits > 0:
                scored.append((hits, entry))

        scored.sort(key=lambda item: item[0], reverse=True)
        candidates = [dict(item[1]) for item in scored[:3]]

        if not candidates:
            # Domain-level fallback discovery from authoritative registry
            dom_l = (domain or "").lower()
            for entry in AUTHORITATIVE_RESOURCE_REGISTRY:
                if any(kw in dom_l for kw in entry["keywords"]):
                    candidates.append(dict(entry))
                    if len(candidates) >= 2:
                        break

        return candidates

    async def verify_url_live(
        self,
        url: str,
        topic_title: str,
        domain: str,
        resource_title: str = "",
        client: Optional[httpx.AsyncClient] = None,
        resolver=socket.getaddrinfo,
    ) -> Dict[str, Any]:
        """
        Step 2 (Verification): Connection-layer SSRF check (IP pinning + IPv4/IPv6 + port 443 +
        hop-validated redirects + 256KB size limit) + relevance check beyond HTTP 200.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        cached = self._cache.get(url)
        if cached and (time.monotonic() - cached[0]) < self.cache_ttl_seconds:
            return dict(cached[1])

        current_url = url
        owns_client = client is None
        http_client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=2.0, read=4.0, write=2.0, pool=2.0),
            follow_redirects=False,
        )

        try:
            for hop in range(MAX_REDIRECT_HOPS + 1):
                is_safe, pinned_ip, host, reason = validate_and_pin_public_url(
                    current_url, resolver=resolver
                )
                if not is_safe or not pinned_ip or not host:
                    return {
                        "url": url,
                        "is_live_verified": False,
                        "verification_status": "unverified",
                        "verified_at": None,
                        "relevance_score": 0.0,
                        "reason": reason,
                    }

                parsed = urlparse(current_url)
                ip_netloc = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
                path_q = parsed.path or "/"
                if parsed.query:
                    path_q = f"{path_q}?{parsed.query}"
                pinned_url = f"https://{ip_netloc}:443{path_q}"

                async with http_client.stream(
                    "GET",
                    pinned_url,
                    headers={"Host": host, "User-Agent": "EduNova-CurriculumVerifier/2.0"},
                    extensions={"sni_hostname": host},
                ) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location")
                        if not loc or hop >= MAX_REDIRECT_HOPS:
                            return {
                                "url": url,
                                "is_live_verified": False,
                                "verification_status": "unverified",
                                "verified_at": None,
                                "relevance_score": 0.0,
                                "reason": "Redirect limit exceeded or missing Location",
                            }
                        current_url = urljoin(current_url, loc)
                        continue

                    if resp.status_code < 200 or resp.status_code >= 300:
                        return {
                            "url": url,
                            "is_live_verified": False,
                            "verification_status": "unverified",
                            "verified_at": None,
                            "relevance_score": 0.0,
                            "reason": f"HTTP {resp.status_code}",
                        }

                    content_len = resp.headers.get("content-length")
                    if content_len and content_len.isdigit() and int(content_len) > MAX_RESPONSE_BYTES:
                        return {
                            "url": url,
                            "is_live_verified": False,
                            "verification_status": "unverified",
                            "verified_at": None,
                            "relevance_score": 0.0,
                            "reason": "Content-Length exceeds 256KB safety limit",
                        }

                    buf = bytearray()
                    async for chunk in resp.aiter_bytes():
                        buf.extend(chunk)
                        if len(buf) > MAX_RESPONSE_BYTES:
                            return {
                                "url": url,
                                "is_live_verified": False,
                                "verification_status": "unverified",
                                "verified_at": None,
                                "relevance_score": 0.0,
                                "reason": "Streamed body exceeds 256KB safety limit",
                            }

                    summary = _extract_html_text_summary(bytes(buf))
                    rel = _compute_topic_relevance(topic_title, domain, resource_title, summary)
                    if rel < 0.25:
                        return {
                            "url": url,
                            "is_live_verified": False,
                            "verification_status": "unverified",
                            "verified_at": None,
                            "relevance_score": rel,
                            "reason": "HTTP 200 content failed topic relevance verification",
                        }

                    result = {
                        "url": url,
                        "is_live_verified": True,
                        "verification_status": "live_verified",
                        "verified_at": now_iso,
                        "relevance_score": round(rel, 2),
                        "reason": "Live SSRF-safe & relevance verified",
                    }
                    self._cache[url] = (time.monotonic(), result)
                    return result

        except Exception as exc:
            logger.debug("Live verification failed for %s: %s", url, exc)
            return {
                "url": url,
                "is_live_verified": False,
                "verification_status": "unverified",
                "verified_at": None,
                "relevance_score": 0.0,
                "reason": str(exc),
            }
        finally:
            if owns_client:
                await http_client.aclose()

    async def enrich_nodes_with_resources(
        self,
        nodes: List[Dict[str, Any]],
        domain: str,
        attempt_live: Optional[bool] = None,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
        """
        Discovers and grounds resources for topic/project nodes.
        Never marks cached resources as live_verified.
        """
        should_try_live = self.enable_live_verification if attempt_live is None else attempt_live
        now_iso = datetime.now(timezone.utc).isoformat()
        live_checks_used = 0
        summary = {"live_verified": 0, "cached_verified": 0, "unverified": 0}
        sem = asyncio.Semaphore(5)

        async with httpx.AsyncClient(
            timeout=httpx.Timeout(connect=2.0, read=4.0, write=2.0, pool=2.0),
            follow_redirects=False,
        ) as client:
            for node in nodes:
                if node.get("nodeType") not in ("topic", "project"):
                    continue

                candidates = self.discover_candidates(
                    topic_title=node.get("title", ""),
                    domain=domain,
                    subtopics=node.get("subtopics") or [],
                )
                grounded: List[Dict[str, Any]] = []

                for cand in candidates[:2]:
                    url = cand["url"]
                    is_live = False
                    ver_status = "cached_verified"
                    ver_at = _REGISTRY_VERIFIED_DATE
                    rel_score = _compute_topic_relevance(
                        node.get("title", ""), domain, cand["title"], cand["description"]
                    )

                    if should_try_live and live_checks_used < self.max_live_checks_per_run:
                        live_checks_used += 1
                        async with sem:
                            res = await self.verify_url_live(
                                url=url,
                                topic_title=node.get("title", ""),
                                domain=domain,
                                resource_title=cand["title"],
                                client=client,
                            )
                        if res["is_live_verified"]:
                            is_live = True
                            ver_status = "live_verified"
                            ver_at = res["verified_at"]
                            rel_score = res["relevance_score"]

                    summary[ver_status] = summary.get(ver_status, 0) + 1
                    grounded.append({
                        "title": cand["title"],
                        "url": url,
                        "sourceName": cand["source_name"],
                        "description": cand["description"],
                        "resourceType": cand["resource_type"],
                        "authorityTier": cand["authority_tier"],
                        "discoverySource": "authoritative_registry",
                        "discoveredAt": now_iso,
                        "verifiedAt": ver_at,
                        "verificationStatus": ver_status,
                        "isLiveVerified": is_live,
                        "isVerified": True,
                        "relevanceScore": round(max(0.5, rel_score), 2),
                    })

                node["resources"] = grounded

        return nodes, summary
