from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LC_", env_file=".env", extra="ignore")

    data_dir: Path = Path("./data")

    # Admin panel
    admin_host: str = "0.0.0.0"
    admin_port: int = 8080
    admin_password: str | None = None
    secret_key: str | None = None
    backup_keep: int = 14
    backup_interval_hours: float = 12

    # Discovery
    game_name: str = "Grand Theft Auto VI"
    language: str = "RU"
    whitelist: list[str] = ["buster", "evelone2004", "strogo", "recrent", "t2x2", "skywhywalker"]
    blacklist: list[str] = []
    whitelist_any_game: bool = False
    auto_discover: bool = True
    min_viewers: int = 5000
    max_streams: int = 8
    discovery_interval: int = 60
    drop_after_misses: int = 3

    # Ingest
    quality: str = "720p60,720p,best"
    quality_low: str = "720p60,720p,480p,best"   # streams below hq_min_viewers: lighter to record and to cut
    hq_min_viewers: int = 1500
    buffer_seconds: int = 900
    segment_seconds: int = 2

    # Detection
    trigger_score: float = 4.0
    cooldown: float = 120.0
    baseline_seconds: int = 300
    warmup_seconds: int = 60
    reaction_delay: float = 3.0
    clip_before: float = 30.0
    clip_after: float = 25.0

    # Render
    layout: str = "blur"  # blur | facecam
    facecam: dict[str, list[float]] = {}  # login -> [x, y, w, h] as fractions of the source frame
    gameplay_height: int = 900
    video_encoder: str = "libx264"  # libx264 | h264_nvenc
    output_fps: int = 30
    render_concurrency: int = 2
    render_parallel: int = 1
    min_clean_seconds: float = 12.0
    max_black_seconds: float = 0.4
    font_file: str = "/usr/share/fonts/opentype/montserrat/Montserrat-ExtraBold.otf"
    subtitles: bool = True
    mask_subtitles: bool = True
    source_padding: float = 15.0
    whisper_model: str = "small"
    whisper_device: str = "auto"
    whisper_compute_type: str = "int8"
    whisper_cpu_threads: int = 2
    whisper_parallel: int = 2
    whisper_beam: int = 5
    subs_correction: bool = True
    critic: bool = True
    critic_min_score: float = 0.0

    # Titles
    openrouter_api_key: str | None = None
    openrouter_model: str = "google/gemini-2.5-flash"
    hashtags: list[str] = ["#gta6", "#gta", "#shorts"]

    # Publishing; empty list = dry-run (files and meta.json only)
    publish_targets: list[str] = []
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    vk_access_token: str | None = None
    vk_group_id: int | None = None
    youtube_client_id: str | None = None
    youtube_client_secret: str | None = None
    youtube_refresh_token: str | None = None
    youtube_privacy: str = "public"
    publish_paused: bool = False
    max_publish_age_min: int = 30
    publish_retries: int = 0               # extra tries after a DeadSouls failure: first the profile is checked (the post may have gone out), then the clip is queued again
    retry_after_min: float = 15

    # Retention: rendered clips are deleted after N hours (published ones are kept longer)
    retention_hours: float = 12
    retention_published_hours: float = 72
    retention_source_hours: float = 6
    retention_review_hours: float = 48   # low-quality previews of rejected moments, for checking the scoring
    review_previews: bool = True
    topclips: bool = True                  # ready-made viewer clips of the project category are an extra supply of moments
    topclips_min_views: int = 150
    topclips_per_run: int = 12
    topclips_interval_min: int = 10
    video_judge: bool = True               # a video model writes an event log of the candidate before the judge scores it
    video_model: str = "google/gemini-2.5-flash"
    scan_logins: list[str] = []            # streams a video model watches continuously, independent of chat spikes (costs about $0.005 per look)
    scan_model: str = "google/gemini-2.5-flash-lite"   # about a third of the price of the full model; a look only asks "is there a moment right now"
    scan_budget_day: float = 8.0           # dollars per day for continuous scanning: it stops by itself when spent
    scan_interval_s: int = 45
    scan_min_score: int = 55
    shadow_rate: float = 0.1             # share of detector-rejected moments that the judge still scores (calibration sample)

    # Owner alerts via the Telegram bot of the first Telegram target
    alerts_chat_id: str | None = None

    # Views of TikTok posts from an external data provider (the farm accounts have no official API)
    stats_provider: str = ""          # "" (off) | "scrapecreators"
    stats_api_key: str | None = None
    stats_interval_min: float = 180
    stats_days: int = 7               # posts younger than this are followed
    stats_daily_cap: int = 400        # provider requests per day, a hard stop against a runaway bill
    digest_hour: int = 9   # Moscow hour of the daily summary in Telegram (needs the alerts chat)
    timezone: str = "Europe/Moscow"
    dedup_window: float = 25.0
    max_targets_per_clip: int = 3
    review_ttl_min: float = 120
    no_official_auto: bool = False        # clips on the official tournament feed are never published automatically (rights): a human decides
    video_credit: bool = True              # burn "twitch.tv/<nick>" into the video (TikTok may treat another platform's link or logo as a reason to skip the For You feed)
    credit_ab: bool = False                # experiment: every second clip is rendered without the burned-in credit
    question_ab: bool = False              # experiment: every second clip carries a question for viewers (last seconds of the video and the caption)
    short_ab: bool = False                 # experiment: every second clip is cut to 12-20 s, analytics compares the two arms
    trust_detector_score: float = 0.0     # from this detector score the judge's virality and hook no longer reject a clip (0 = off)
    auto_skip_virality: float = 40
    usd_rub: float = 95.0
    process_min_score: float = 8.0
    min_speech_words: int = 6
    min_hook: float = 5.0
    cold_open: bool = True
    sfx: bool = True
    max_render_queue_sec: float = 240
    clip_stagger_min: float = 10.0
    feature_days: float = 14
    judge_model: str = "anthropic/claude-sonnet-4.6"
    openai_api_key: str = ""
    openai_judge_model: str = "gpt-4.1-mini"
    model_trigger: bool = True
    train_hours: float = 6

    @property
    def buffer_dir(self) -> Path:
        return self.data_dir / "buffer"

    @property
    def clips_dir(self) -> Path:
        return self.data_dir / "clips"


# Settings editable from the admin panel; stored in the DB and applied without restart.
EDITABLE = [
    "game_name", "language", "whitelist_any_game", "auto_discover", "min_viewers",
    "max_streams", "trigger_score", "cooldown", "warmup_seconds", "reaction_delay", "clip_before", "clip_after",
    "layout", "subtitles", "mask_subtitles", "hashtags", "openrouter_api_key", "openrouter_model", "judge_model", "openai_api_key", "openai_judge_model", "model_trigger", "train_hours", "publish_paused",
    "max_publish_age_min", "publish_retries", "retry_after_min", "retention_hours", "retention_published_hours", "retention_source_hours", "alerts_chat_id",
    "dedup_window", "source_padding", "buffer_seconds", "max_targets_per_clip", "clip_stagger_min", "review_ttl_min", "max_render_queue_sec", "auto_skip_virality", "trust_detector_score", "short_ab", "question_ab", "video_credit", "credit_ab", "no_official_auto", "usd_rub", "process_min_score", "min_speech_words", "min_hook", "cold_open", "sfx", "review_previews", "shadow_rate", "retention_review_hours", "video_judge", "video_model", "scan_logins", "scan_model", "scan_budget_day", "scan_interval_s", "scan_min_score", "digest_hour", "topclips", "topclips_min_views", "topclips_per_run", "topclips_interval_min", "stats_provider", "stats_api_key", "stats_interval_min", "stats_days", "stats_daily_cap",
]
SECRET_FIELDS = {"openai_api_key", "openrouter_api_key", "stats_api_key", "bot_token", "access_token", "client_secret", "refresh_token"}

settings = Settings()
