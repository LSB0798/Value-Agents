# valueagents/cli/utils.py
import questionary
from typing import List, Optional, Tuple, Dict

from rich.console import Console

from cli.models import AnalystType
from valueagents.llm_clients.model_catalog import get_model_options

console = Console()

TICKER_INPUT_EXAMPLES = "Examples: SPY, CNC.TO, 7203.T, 0700.HK"

ANALYST_ORDER = [
    ("Market Analyst", AnalystType.MARKET),
    ("Social Media Analyst", AnalystType.SOCIAL),
    ("News Analyst", AnalystType.NEWS),
    ("Fundamentals Analyst", AnalystType.FUNDAMENTALS),
]


def get_ticker() -> str:
    """Prompt the user to enter a ticker symbol."""
    ticker = questionary.text(
        f"Enter the exact ticker symbol to analyze ({TICKER_INPUT_EXAMPLES}):",
        validate=lambda x: len(x.strip()) > 0 or "Please enter a valid ticker symbol.",
        style=questionary.Style(
            [
                ("text", "fg:green"),
                ("highlighted", "noinherit"),
            ]
        ),
    ).ask()

    if not ticker:
        console.print("\n[red]No ticker symbol provided. Exiting...[/red]")
        exit(1)

    return normalize_ticker_symbol(ticker)


def normalize_ticker_symbol(ticker: str) -> str:
    """Normalize ticker input while preserving exchange suffixes."""
    return ticker.strip().upper()


def get_analysis_date() -> str:
    """Prompt the user to enter a date in YYYY-MM-DD format."""
    import re
    from datetime import datetime

    def validate_date(date_str: str) -> bool:
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_str):
            return False
        try:
            datetime.strptime(date_str, "%Y-%m-%d")
            return True
        except ValueError:
            return False

    date = questionary.text(
        "Enter the analysis date (YYYY-MM-DD):",
        validate=lambda x: validate_date(x.strip())
        or "Please enter a valid date in YYYY-MM-DD format.",
        style=questionary.Style(
            [
                ("text", "fg:green"),
                ("highlighted", "noinherit"),
            ]
        ),
    ).ask()

    if not date:
        console.print("\n[red]No date provided. Exiting...[/red]")
        exit(1)

    return date.strip()


def select_analysts() -> List[AnalystType]:
    """Select analysts using an interactive checkbox."""
    choices = questionary.checkbox(
        "Select Your [Analysts Team]:",
        choices=[
            questionary.Choice(display, value=value) for display, value in ANALYST_ORDER
        ],
        instruction="\n- Press Space to select/unselect analysts\n- Press 'a' to select/unselect all\n- Press Enter when done",
        validate=lambda x: len(x) > 0 or "You must select at least one analyst.",
        style=questionary.Style(
            [
                ("checkbox-selected", "fg:green"),
                ("selected", "fg:green noinherit"),
                ("highlighted", "noinherit"),
                ("pointer", "noinherit"),
            ]
        ),
    ).ask()

    if not choices:
        console.print("\n[red]No analysts selected. Exiting...[/red]")
        exit(1)

    return choices


def select_research_depth() -> int:
    """Select research depth using an interactive selection."""

    # Define research depth options with their corresponding values
    DEPTH_OPTIONS = [
        ("Shallow - Quick research, few debate and strategy discussion rounds", 1),
        ("Medium - Middle ground, moderate debate rounds and strategy discussion", 3),
        ("Deep - Comprehensive research, in depth debate and strategy discussion", 5),
    ]

    choice = questionary.select(
        "Select Your [Research Depth]:",
        choices=[
            questionary.Choice(display, value=value) for display, value in DEPTH_OPTIONS
        ],
        instruction="\n- Use arrow keys to navigate\n- Press Enter to select",
        style=questionary.Style(
            [
                ("selected", "fg:yellow noinherit"),
                ("highlighted", "fg:yellow noinherit"),
                ("pointer", "fg:yellow noinherit"),
            ]
        ),
    ).ask()

    if choice is None:
        console.print("\n[red]No research depth selected. Exiting...[/red]")
        exit(1)

    return choice


def _fetch_openrouter_models() -> List[Tuple[str, str]]:
    """Fetch available models from the OpenRouter API."""
    import requests
    try:
        resp = requests.get("https://openrouter.ai/api/v1/models", timeout=10)
        resp.raise_for_status()
        models = resp.json().get("data", [])
        return [(m.get("name") or m["id"], m["id"]) for m in models]
    except Exception as e:
        console.print(f"\n[yellow]Could not fetch OpenRouter models: {e}[/yellow]")
        return []


def select_openrouter_model() -> str:
    """Select an OpenRouter model from the newest available, or enter a custom ID."""
    models = _fetch_openrouter_models()

    choices = [questionary.Choice(name, value=mid) for name, mid in models[:5]]
    choices.append(questionary.Choice("Custom model ID", value="custom"))

    choice = questionary.select(
        "Select OpenRouter Model (latest available):",
        choices=choices,
        instruction="\n- Use arrow keys to navigate\n- Press Enter to select",
        style=questionary.Style([
            ("selected", "fg:magenta noinherit"),
            ("highlighted", "fg:magenta noinherit"),
            ("pointer", "fg:magenta noinherit"),
        ]),
    ).ask()

    if choice is None or choice == "custom":
        return questionary.text(
            "Enter OpenRouter model ID (e.g. google/gemma-4-26b-a4b-it):",
            validate=lambda x: len(x.strip()) > 0 or "Please enter a model ID.",
        ).ask().strip()

    return choice


def ask_openai_reasoning_effort() -> str:
    """Ask for OpenAI reasoning effort level."""
    choices = [
        questionary.Choice("Medium (Default)", "medium"),
        questionary.Choice("XHigh (More thorough)", "xhigh"),
        # questionary.Choice("High (More thorough)", "high"),
        questionary.Choice("Low (Faster)", "low"),
    ]
    return questionary.select(
        "Select Reasoning Effort:",
        choices=choices,
        style=questionary.Style([
            ("selected", "fg:cyan noinherit"),
            ("highlighted", "fg:cyan noinherit"),
            ("pointer", "fg:cyan noinherit"),
        ]),
    ).ask()


def ask_anthropic_effort() -> str | None:
    """Ask for Anthropic effort level.

    Controls token usage and response thoroughness on Claude 4.5+ and 4.6 models.
    """
    return questionary.select(
        "Select Effort Level:",
        choices=[
            questionary.Choice("High (recommended)", "high"),
            questionary.Choice("Medium (balanced)", "medium"),
            questionary.Choice("Low (faster, cheaper)", "low"),
        ],
        style=questionary.Style([
            ("selected", "fg:cyan noinherit"),
            ("highlighted", "fg:cyan noinherit"),
            ("pointer", "fg:cyan noinherit"),
        ]),
    ).ask()


def ask_gemini_thinking_config() -> str | None:
    """Ask for Gemini thinking configuration.

    Returns thinking_level: "high" or "minimal".
    Client maps to appropriate API param based on model series.
    """
    return questionary.select(
        "Select Thinking Mode:",
        choices=[
            questionary.Choice("Enable Thinking (recommended)", "high"),
            questionary.Choice("Minimal/Disable Thinking", "minimal"),
        ],
        style=questionary.Style([
            ("selected", "fg:green noinherit"),
            ("highlighted", "fg:green noinherit"),
            ("pointer", "fg:green noinherit"),
        ]),
    ).ask()


def ask_output_language() -> str:
    """Ask for report output language."""
    choice = questionary.select(
        "Select Output Language:",
        choices=[
            questionary.Choice("English (default)", "English"),
            questionary.Choice("Chinese (中文)", "Chinese"),
            questionary.Choice("Japanese (日本語)", "Japanese"),
            questionary.Choice("Korean (한국어)", "Korean"),
            questionary.Choice("Hindi (हिन्दी)", "Hindi"),
            questionary.Choice("Spanish (Español)", "Spanish"),
            questionary.Choice("Portuguese (Português)", "Portuguese"),
            questionary.Choice("French (Français)", "French"),
            questionary.Choice("German (Deutsch)", "German"),
            questionary.Choice("Arabic (العربية)", "Arabic"),
            questionary.Choice("Russian (Русский)", "Russian"),
            questionary.Choice("Custom language", "custom"),
        ],
        style=questionary.Style([
            ("selected", "fg:yellow noinherit"),
            ("highlighted", "fg:yellow noinherit"),
            ("pointer", "fg:yellow noinherit"),
        ]),
    ).ask()

    if choice == "custom":
        return questionary.text(
            "Enter language name (e.g. Turkish, Vietnamese, Thai, Indonesian):",
            validate=lambda x: len(x.strip()) > 0 or "Please enter a language name.",
        ).ask().strip()

    return choice


# ========================================================================= #
# ===================== 替换以下三个函数 用于金融主功能 ====================== #
import os
_SINGLE_MODEL_NAME = None

def select_llm_provider() -> tuple[str, str | None]:
    """使用单一 OpenAI 兼容 API，用户只需输入 URL 和模型名一次"""
    global _SINGLE_MODEL_NAME
    from valueagents.settings import settings

    console.print("\n[bold cyan]⚙️  Single API Mode (OpenAI-compatible)[/bold cyan]")
    
    api_url = questionary.text(
        "Enter API base URL (with /v1 suffix):",
        default=settings.main_llm_base_url,
        validate=lambda x: x.startswith("http") or "Must be a valid HTTP/HTTPS URL",
    ).ask()
    if not api_url:
        console.print("[red]No URL provided. Exiting...[/red]")
        exit(1)
    
    model_name = questionary.text(
        "Enter model name (used for ALL agents):",
        default=settings.main_llm_model,
        validate=lambda x: len(x.strip()) > 0 or "Model name cannot be empty",
    ).ask()
    if not model_name:
        console.print("[red]No model name provided. Exiting...[/red]")
        exit(1)
    
    _SINGLE_MODEL_NAME = model_name.strip()

    return "openai", api_url

def select_llm_provider_old() -> tuple[str, str | None]:
    """使用单一 OpenAI 兼容 API，用户只需输入 URL 和模型名一次"""
    global _SINGLE_MODEL_NAME
    console.print("\n[bold cyan]⚙️  Single API Mode (OpenAI-compatible)[/bold cyan]")
    
    api_url = questionary.text(
        "Enter API base URL (with /v1 suffix):",
        default="http://10.20.223.75:8001/v1",
        validate=lambda x: x.startswith("http") or "Must be a valid HTTP/HTTPS URL",
    ).ask()
    if not api_url:
        console.print("[red]No URL provided. Exiting...[/red]")
        exit(1)
    
    model_name = questionary.text(
        "Enter model name (used for ALL agents):",
        default="qwen3.6-27B",
        validate=lambda x: len(x.strip()) > 0 or "Model name cannot be empty",
    ).ask()
    if not model_name:
        console.print("[red]No model name provided. Exiting...[/red]")
        exit(1)
    
    _SINGLE_MODEL_NAME = model_name.strip()

    return "openai", api_url

def select_shallow_thinking_agent(provider: str) -> str:
    """直接返回之前缓存的模型名"""
    global _SINGLE_MODEL_NAME
    if _SINGLE_MODEL_NAME is None:
        console.print("[red]Please select LLM provider first. Exiting...[/red]")
        exit(1)
    return _SINGLE_MODEL_NAME

def select_deep_thinking_agent(provider: str) -> str:
    """与浅层思考使用相同模型"""
    global _SINGLE_MODEL_NAME
    if _SINGLE_MODEL_NAME is None:
        console.print("[red]Please select LLM provider first. Exiting...[/red]")
        exit(1)
    return _SINGLE_MODEL_NAME


# ========================================================================= #
# ===================== 替换以下三个函数 用于 LLM 压缩 ====================== #
import os
_COMPRESS_MODEL_NAME = None

def compress_llm_provider() -> tuple[str, str | None]:
    """使用单一 OpenAI 兼容 API，用户只需输入 URL 和模型名一次"""
    global _COMPRESS_MODEL_NAME
    from valueagents.settings import settings

    console.print("\n[bold cyan]⚙️  Single API Mode (OpenAI-compatible)[/bold cyan]")
    
    api_url = questionary.text(
        "Enter API base URL (with /v1 suffix):",
        default=settings.compress_api_url,
        validate=lambda x: x.startswith("http") or "Must be a valid HTTP/HTTPS URL",
    ).ask()
    if not api_url:
        console.print("[red]No URL provided. Exiting...[/red]")
        exit(1)
    
    model_name = questionary.text(
        "Enter model name (used for ALL agents):",
        default=settings.compress_model,
        validate=lambda x: len(x.strip()) > 0 or "Model name cannot be empty",
    ).ask()
    if not model_name:
        console.print("[red]No model name provided. Exiting...[/red]")
        exit(1)
    
    _COMPRESS_MODEL_NAME = model_name.strip()

    return "openai", api_url

def compress_llm_provider_old() -> tuple[str, str | None]:
    """使用单一 OpenAI 兼容 API，用户只需输入 URL 和模型名一次"""
    global _COMPRESS_MODEL_NAME
    console.print("\n[bold cyan]⚙️  Single API Mode (OpenAI-compatible)[/bold cyan]")
    
    api_url = questionary.text(
        "Enter API base URL (with /v1 suffix):",
        default="http://10.20.223.83:61273/v1",
        validate=lambda x: x.startswith("http") or "Must be a valid HTTP/HTTPS URL",
    ).ask()
    if not api_url:
        console.print("[red]No URL provided. Exiting...[/red]")
        exit(1)
    
    model_name = questionary.text(
        "Enter model name (used for ALL agents):",
        default="qwen3_32B",
        validate=lambda x: len(x.strip()) > 0 or "Model name cannot be empty",
    ).ask()
    if not model_name:
        console.print("[red]No model name provided. Exiting...[/red]")
        exit(1)
    
    _COMPRESS_MODEL_NAME = model_name.strip()
    
    return "openai", api_url

def compress_shallow_thinking_agent(provider: str) -> str:
    """直接返回之前缓存的模型名"""
    global _COMPRESS_MODEL_NAME
    if _COMPRESS_MODEL_NAME is None:
        console.print("[red]Please compress LLM provider first. Exiting...[/red]")
        exit(1)
    return _COMPRESS_MODEL_NAME

def compress_deep_thinking_agent(provider: str) -> str:
    """与浅层思考使用相同模型"""
    global _COMPRESS_MODEL_NAME
    if _COMPRESS_MODEL_NAME is None:
        console.print("[red]Please compress LLM provider first. Exiting...[/red]")
        exit(1)
    return _COMPRESS_MODEL_NAME

def select_master_analysts() -> list[str]:
    """多选大师分析师（Phase 6a）。

    Returns:
        list of master skill names, e.g. ["warren_buffett_analyst", "charlie_munger_analyst"]
    """
    MASTER_CHOICES = [
        ("Warren Buffett", "warren_buffett_analyst"),
        ("Charlie Munger", "charlie_munger_analyst"),
        ("Ben Graham", "ben_graham_analyst"),
        ("Peter Lynch", "peter_lynch_analyst"),
        ("Phil Fisher", "phil_fisher_analyst"),
        ("Bill Ackman", "bill_ackman_analyst"),
        ("Michael Burry", "michael_burry_analyst"),
        ("Aswath Damodaran", "aswath_damodaran_analyst"),
        ("Mohnish Pabrai", "mohnish_pabrai_analyst"),
        ("Nassim Taleb", "nassim_taleb_analyst"),
        ("Cathie Wood", "cathie_wood_analyst"),
        ("Stanley Druckenmiller", "stanley_druckenmiller_analyst"),
        ("Rakesh Jhunjhunwala", "rakesh_jhunjhunwala_analyst"),
        ("Fundamental Analyst", "fundamental_analyst"),
        ("Growth Analyst", "growth_analyst"),
        ("News Sentiment", "news_sentiment_analyst"),
        ("Sentiment Analyst", "sentiment_analyst"),
        ("Technical Analyst", "technical_analyst"),
        ("Valuation Analyst", "valuation_analyst"),
    ]

    choices = questionary.checkbox(
        "Select master analysts (recommend 3-5):",
        choices=[questionary.Choice(name, value=val) for name, val in MASTER_CHOICES],
        instruction="\n- Space to select, Enter to confirm\n- Recommend 3-5 for best latency",
        validate=lambda x: len(x) > 0 or "Select at least one master",
        style=questionary.Style([
            ("checkbox-selected", "fg:magenta"),
            ("selected", "fg:magenta noinherit"),
            ("highlighted", "noinherit"),
        ]),
    ).ask()

    if not choices:
        console.print("\n[yellow]No masters selected. Using default 3.[/yellow]")
        return ["warren_buffett_analyst", "charlie_munger_analyst", "ben_graham_analyst"]

    return choices