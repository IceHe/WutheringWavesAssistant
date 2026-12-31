import re
import unicodedata
from enum import StrEnum
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.util import file_util


def alias_generator(name: str) -> str:
    """
    gameLanguage -> GameLanguage
    bossRush -> BossRush
    """
    return name[0].upper() + name[1:]


class ConfigBase(BaseModel):
    model_config = ConfigDict(
        extra="ignore",  # 忽略未知字段
        populate_by_name=True,  # 支持字段名和别名
        alias_generator=alias_generator,
        frozen=True,
    )

    _path: Path | None = None  # 配置文件路径，不导出到 JSON

    @property
    def path(self) -> Path | None:
        return self._path

    # ---------- 加载 ----------

    @classmethod
    def from_dict(cls, data: dict):
        return cls.model_validate(data)

    @classmethod
    def from_json(cls, json_str: str):
        return cls.model_validate_json(json_str)

    @classmethod
    def load(cls, path: str | Path):
        path = Path(path)
        conf = cls.from_json(path.read_text(encoding="utf-8"))
        conf._path = path
        return conf

    @classmethod
    def read_text(cls, path: str | Path) -> str:
        return Path(path).read_text(encoding="utf-8")

    # ---------- 导出 ----------

    def to_dict(self) -> dict:
        return self.model_dump(by_alias=True)

    def to_json(self) -> str:
        return self.model_dump_json(
            by_alias=True,
            indent=4,
        )

    def save(self, path: str | Path):
        Path(path).write_text(
            self.to_json(),
            encoding="utf-8",
        )


class BossConfig(ConfigBase):
    autoRestartPeriod: str | None = None
    bossName: list[str] | None = None


TacetNestSelection = Literal["All"] | list[str]


class DailyConfig(ConfigBase):
    weeklyChallenge: str | None = None
    weeklyChallengeOpen: bool | None = None
    tacetSuppression: str | None = None
    tacetSuppressionOpen: bool | None = None
    tacetSuppressionRewardWaypoint: bool = False
    forgeryChallenge: str | None = None
    forgeryChallengeOpen: bool | None = None
    simulationChallenge: str | None = None
    simulationChallengeOpen: bool | None = None
    bossChallenge: str | None = None
    bossChallengeOpen: bool | None = None
    nightmarePurification: str | list[str] | None = None
    nightmarePurificationOpen: bool | None = None
    tacetDiscordNest: str | list[str] | None = None
    tacetDiscordNestOpen: bool | None = None
    activity: str | None = None
    activityOpen: bool | None = None
    activityWeeklyOpen: bool | None = None
    skipPhantasmaDreamland: bool = False
    mail: str | None = None
    mailOpen: bool | None = None
    pioneerPodcast: str | None = None
    pioneerPodcastOpen: bool | None = None
    startGame: bool | None = None
    muteGame: bool | None = None
    unmuteGame: bool | None = None
    overseasAfterDaily: bool = False
    exitAfterDaily: bool = False
    closeGameAfterDaily: bool = False
    dailyDoubleOnly: bool = False
    multiAccount: bool = False
    accountSuffixes: str = ""
    accountDisabledSuffixes: list[str] = Field(default_factory=list)
    accountTacetSuppression: dict[str, str] = Field(default_factory=dict)
    accountForgeryChallenge: dict[str, str] = Field(default_factory=dict)
    accountWeeklyChallenge: dict[str, str] = Field(default_factory=dict)
    accountTacetSuppressionDisabledSuffixes: list[str] = Field(default_factory=list)
    accountForgeryChallengeDisabledSuffixes: list[str] = Field(default_factory=list)
    accountWeeklyChallengeDisabledSuffixes: list[str] = Field(default_factory=list)
    accountTacetDiscordNest: dict[str, TacetNestSelection] = Field(default_factory=dict)

    @field_validator("accountDisabledSuffixes", "accountTacetSuppressionDisabledSuffixes",
                     "accountForgeryChallengeDisabledSuffixes", "accountWeeklyChallengeDisabledSuffixes")
    @classmethod
    def normalize_disabled_suffixes(cls, suffixes: list[str]) -> list[str]:
        return list(dict.fromkeys(normalize_daily_account_suffix(suffix) for suffix in suffixes))

    @field_validator("accountTacetSuppression", "accountForgeryChallenge", "accountWeeklyChallenge", "accountTacetDiscordNest")
    @classmethod
    def normalize_account_override_suffixes(cls, overrides):
        normalized = {normalize_daily_account_suffix(suffix): selection for suffix, selection in overrides.items()}
        if len(normalized) != len(overrides):
            raise ValueError("Account settings contain duplicate suffixes.")
        return normalized


ACCOUNT_SUFFIX_PATTERN = r"[A-Za-z0-9]{4}"


def split_daily_account_suffixes(value: str) -> tuple[str, ...]:
    text = unicodedata.normalize("NFKC", value).strip()
    return tuple(filter(None, re.split(r"[\s,;、]+", text)))


def normalize_daily_account_suffix(value: str) -> str:
    suffix = unicodedata.normalize("NFKC", value).strip()
    if not re.fullmatch(ACCOUNT_SUFFIX_PATTERN, suffix):
        raise ValueError("Each account suffix must have four letters or digits.")
    return suffix.upper()


def parse_daily_account_suffixes(value: str) -> tuple[str, ...]:
    suffixes = tuple(normalize_daily_account_suffix(part) for part in split_daily_account_suffixes(value))
    if not suffixes:
        raise ValueError("Select at least one account for dailies.")
    if len(set(suffixes)) != len(suffixes):
        raise ValueError("Each account suffix may only be listed once.")
    return suffixes


class ExploreConfig(ConfigBase):
    autoCombat: bool | None = None
    autoCombatOnEngage: bool = False
    autoPickup: bool | None = None
    skipStory: bool | None = None
    autoDialogue: bool | None = None
    autoCombatShortcut1Open: bool | None = None
    autoCombatShortcut2Open: bool | None = None
    autoCombatShortcut3Open: bool | None = None
    autoCombatShortcut4Open: bool | None = None
    autoCombatShortcut3: str | None = None
    autoCombatShortcut4: str | None = None


class CombatBackend(StrEnum):
    WWA = "WWA"
    OKWW = "OKWW"


class GameConfig(ConfigBase):
    combatBackend: CombatBackend = CombatBackend.WWA
    gameLanguage: str | None = None
    resourceQuality: str | None = None
    gamePath: str | None = None
    device: str | None = None
    cloudGamingMode: bool | None = None


class SoarToTheBeatConfig(ConfigBase):
    defaultTemplate: str | None = None
    useUserTemplate: bool | None = None
    userTemplate: str | None = None


class ControlsConfig(ConfigBase):
    moveForward: str | None = None
    moveBackward: str | None = None
    moveLeft: str | None = None
    moveRight: str | None = None
    resonanceSkill: str | None = None
    echoSkill: str | None = None
    resonanceLiberation: str | None = None
    teamMember1: str | None = None
    teamMember2: str | None = None
    teamMember3: str | None = None
    teamMember4: str | None = None
    jump: str | None = None
    pickUp: str | None = None
    useUtility: str | None = None
    map: str | None = None


@dataclass(frozen=True)
class ConfigSnapshot:
    path: str
    content: str

    def rebuild(self) -> "Config":
        cfg = Config.from_json(self.content)
        cfg._path = Path(self.path)
        return cfg


class Config(ConfigBase):
    bossRush: BossConfig = Field(default_factory=BossConfig)
    daily: DailyConfig = Field(default_factory=DailyConfig)
    explore: ExploreConfig = Field(default_factory=ExploreConfig)
    game: GameConfig = Field(default_factory=GameConfig)
    soarToTheBeat: SoarToTheBeatConfig = Field(default_factory=SoarToTheBeatConfig)
    controls: ControlsConfig = Field(default_factory=ControlsConfig)

    @classmethod
    def _conf_path(cls) -> str:
        return str(file_util.get_temp_config("param-config.json"))

    @classmethod
    def load_user_config(cls) -> 'Config':
        return cls.load(cls._conf_path())

    @classmethod
    def snapshot(cls) -> ConfigSnapshot:
        path = cls._conf_path()
        return ConfigSnapshot(path, cls.read_text(path))
