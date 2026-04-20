#!/usr/bin/env python3
"""
Автоматический деплой репозитория с Docker Compose на Ubuntu-сервер.

Что делает скрипт:
1. Проверяет наличие `git` и `docker`.
2. При необходимости интерактивно устанавливает:
   - `git` через apt;
   - `snapd` и `docker` через snap.
3. Создаёт группу `docker` и добавляет в неё указанного пользователя.
4. Настраивает GitHub-доступ:
   - по HTTPS с логином и personal access token;
   - либо по SSH-ключу.
5. Клонирует репозиторий или обновляет его через `git pull`.
6. Запускает проект через Docker Compose.

Поддерживаются:
- `docker compose`
- `docker-compose`

Пример:
    python3 deploy.py \
        --repo https://github.com/owner/repo.git \
        --dest /opt/myapp \
        --branch main \
        --user ubuntu
"""

from __future__ import annotations

import argparse
import getpass
import grp
import os
import pwd
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional, Sequence


class CommandError(RuntimeError):
    """Исключение, возникающее при ошибке выполнения системной команды."""


def run_command(
    command: Sequence[str],
    *,
    check: bool = True,
    capture_output: bool = False,
    text: bool = True,
    cwd: Optional[Path] = None,
    env: Optional[dict[str, str]] = None,
) -> subprocess.CompletedProcess[str]:
    """
    Выполняет системную команду.

    Args:
        command: Последовательность аргументов команды.
        check: Если True, выбрасывает исключение при ненулевом коде возврата.
        capture_output: Если True, захватывает stdout и stderr.
        text: Если True, возвращает текстовый результат.
        cwd: Рабочая директория для запуска команды.
        env: Переменные окружения для процесса.

    Returns:
        Результат выполнения команды.

    Raises:
        CommandError: Если команда завершилась с ошибкой и `check=True`.
    """
    printable: str = " ".join(command)
    print(f"\n>>> {printable}")

    result = subprocess.run(
        list(command),
        check=False,
        capture_output=capture_output,
        text=text,
        cwd=str(cwd) if cwd is not None else None,
        env=env,
    )

    if check and result.returncode != 0:
        stdout: str = result.stdout or ""
        stderr: str = result.stderr or ""
        raise CommandError(
            f"Команда завершилась с ошибкой ({result.returncode}): {printable}\n"
            f"STDOUT:\n{stdout}\nSTDERR:\n{stderr}"
        )

    return result


def command_exists(command_name: str) -> bool:
    """
    Проверяет наличие исполняемого файла в PATH.

    Args:
        command_name: Имя команды.

    Returns:
        True, если команда найдена, иначе False.
    """
    return shutil.which(command_name) is not None


def require_root() -> None:
    """
    Проверяет, что скрипт запущен с root-правами.

    Returns:
        None

    Raises:
        PermissionError: Если скрипт запущен не от root.
    """
    if os.geteuid() != 0:
        raise PermissionError(
            "Этот скрипт нужно запускать от root, например: sudo python3 deploy.py ..."
        )


def apt_update() -> None:
    """
    Обновляет индекс пакетов apt.

    Returns:
        None
    """
    run_command(["apt-get", "update"])


def install_git() -> None:
    """
    Устанавливает Git через apt.

    Returns:
        None
    """
    apt_update()
    run_command(["apt-get", "install", "-y", "git"])


def install_snapd() -> None:
    """
    Устанавливает snapd через apt, если он ещё не установлен.

    Returns:
        None
    """
    if command_exists("snap"):
        print("snap уже установлен.")
        return

    apt_update()
    run_command(["apt-get", "install", "-y", "snapd"])


def install_docker_via_snap() -> None:
    """
    Устанавливает Docker через snap.

    Returns:
        None
    """
    install_snapd()

    result = run_command(
        ["snap", "list", "docker"],
        check=False,
        capture_output=True,
    )

    if result.returncode == 0:
        print("Docker уже установлен через snap.")
        return

    run_command(["snap", "install", "docker"])


def ensure_group_exists(group_name: str) -> None:
    """
    Создаёт группу, если она не существует.

    Args:
        group_name: Имя группы.

    Returns:
        None
    """
    try:
        grp.getgrnam(group_name)
        print(f"Группа '{group_name}' уже существует.")
    except KeyError:
        run_command(["groupadd", group_name])


def user_exists(username: str) -> bool:
    """
    Проверяет существование пользователя в системе.

    Args:
        username: Имя пользователя.

    Returns:
        True, если пользователь существует, иначе False.
    """
    try:
        pwd.getpwnam(username)
        return True
    except KeyError:
        return False


def user_in_group(username: str, group_name: str) -> bool:
    """
    Проверяет, состоит ли пользователь в группе.

    Args:
        username: Имя пользователя.
        group_name: Имя группы.

    Returns:
        True, если пользователь состоит в группе, иначе False.
    """
    user_info = pwd.getpwnam(username)
    primary_gid: int = user_info.pw_gid

    try:
        group_info = grp.getgrnam(group_name)
    except KeyError:
        return False

    if primary_gid == group_info.gr_gid:
        return True

    return username in group_info.gr_mem


def add_user_to_group(username: str, group_name: str) -> None:
    """
    Добавляет пользователя в группу, если он ещё не состоит в ней.

    Args:
        username: Имя пользователя.
        group_name: Имя группы.

    Returns:
        None

    Raises:
        ValueError: Если пользователь не существует.
    """
    if not user_exists(username):
        raise ValueError(f"Пользователь '{username}' не существует.")

    ensure_group_exists(group_name)

    if user_in_group(username, group_name):
        print(f"Пользователь '{username}' уже состоит в группе '{group_name}'.")
        return

    run_command(["usermod", "-aG", group_name, username])
    print(
        f"Пользователь '{username}' добавлен в группу '{group_name}'. "
        "Новая группа может потребовать перелогин."
    )


def ask_yes_no(prompt: str, default: bool = True) -> bool:
    """
    Запрашивает у пользователя подтверждение в формате yes/no.

    Args:
        prompt: Текст приглашения.
        default: Значение по умолчанию при пустом вводе.

    Returns:
        True для ответа yes, False для ответа no.
    """
    suffix: str = "[Y/n]" if default else "[y/N]"
    answer: str = input(f"{prompt} {suffix}: ").strip().lower()

    if not answer:
        return default

    return answer in {"y", "yes", "д", "да"}


def ensure_git_installed_interactive() -> None:
    """
    Проверяет наличие Git и при необходимости предлагает установить его.

    Returns:
        None

    Raises:
        RuntimeError: Если Git не установлен и пользователь отказался от установки.
    """
    if command_exists("git"):
        print("Git уже установлен.")
        return

    if not ask_yes_no("Git не найден. Установить его?"):
        raise RuntimeError("Git требуется для продолжения.")

    install_git()


def ensure_docker_installed_interactive(target_user: str) -> None:
    """
    Проверяет наличие Docker и при необходимости предлагает установить его через snap.

    Также создаёт группу `docker` и добавляет в неё пользователя.

    Args:
        target_user: Пользователь, которого нужно добавить в группу docker.

    Returns:
        None

    Raises:
        RuntimeError: Если Docker не установлен и пользователь отказался от установки.
    """
    if command_exists("docker"):
        print("Docker уже установлен.")
        ensure_group_exists("docker")
        add_user_to_group(target_user, "docker")
        return

    if not ask_yes_no("Docker не найден. Установить snapd и docker через snap?"):
        raise RuntimeError("Docker требуется для продолжения.")

    install_docker_via_snap()
    ensure_group_exists("docker")
    add_user_to_group(target_user, "docker")


def configure_git_identity_interactive(target_user: str) -> None:
    """
    Интерактивно настраивает глобальные имя и email Git для указанного пользователя.

    Args:
        target_user: Имя пользователя, от которого будут выполняться git-команды.

    Returns:
        None
    """
    if not ask_yes_no("Настроить глобальные git user.name и user.email?", default=False):
        return

    git_name: str = input("Введите Git user.name: ").strip()
    git_email: str = input("Введите Git user.email: ").strip()

    if git_name:
        run_as_user(target_user, ["git", "config", "--global", "user.name", git_name])

    if git_email:
        run_as_user(target_user, ["git", "config", "--global", "user.email", git_email])


def ensure_directory(path: Path, owner_user: Optional[str] = None) -> None:
    """
    Создаёт директорию, если она отсутствует, и при необходимости меняет владельца.

    Args:
        path: Путь к директории.
        owner_user: Имя пользователя-владельца.

    Returns:
        None
    """
    path.mkdir(parents=True, exist_ok=True)

    if owner_user is not None:
        user_info = pwd.getpwnam(owner_user)
        os.chown(path, user_info.pw_uid, user_info.pw_gid)


def run_as_user(
    username: str,
    command: Sequence[str],
    *,
    cwd: Optional[Path] = None,
    env_overrides: Optional[dict[str, str]] = None,
    check: bool = True,
    capture_output: bool = False,
) -> subprocess.CompletedProcess[str]:
    """
    Выполняет команду от имени указанного пользователя через `sudo -u`.

    Args:
        username: Имя пользователя.
        command: Команда и её аргументы.
        cwd: Рабочая директория.
        env_overrides: Дополнительные переменные окружения.
        check: Если True, проверяет код завершения.
        capture_output: Если True, захватывает stdout и stderr.

    Returns:
        Результат выполнения команды.
    """
    user_info = pwd.getpwnam(username)
    env: dict[str, str] = {
        "HOME": user_info.pw_dir,
        "USER": username,
        "LOGNAME": username,
        "PATH": os.environ.get("PATH", ""),
    }

    if env_overrides:
        env.update(env_overrides)

    return run_command(
        ["sudo", "-u", username, *command],
        cwd=cwd,
        env=env,
        check=check,
        capture_output=capture_output,
    )


def normalize_github_https_url(repo_url: str, username: str, token: str) -> str:
    """
    Преобразует обычный GitHub HTTPS URL в URL с встраиванием логина и токена.

    Args:
        repo_url: Исходный URL репозитория.
        username: GitHub-логин.
        token: GitHub personal access token.

    Returns:
        URL для HTTPS-аутентификации.

    Raises:
        ValueError: Если URL не является HTTPS GitHub URL.
    """
    prefix: str = "https://github.com/"
    if not repo_url.startswith(prefix):
        raise ValueError("Для HTTPS-авторизации ожидается URL вида https://github.com/owner/repo.git")

    return repo_url.replace("https://", f"https://{username}:{token}@")


def ensure_ssh_key_for_user(target_user: str) -> Path:
    """
    Создаёт SSH-ключ для пользователя, если он отсутствует.

    Args:
        target_user: Имя пользователя.

    Returns:
        Путь к публичному SSH-ключу.
    """
    user_info = pwd.getpwnam(target_user)
    ssh_dir: Path = Path(user_info.pw_dir) / ".ssh"
    private_key: Path = ssh_dir / "id_ed25519"
    public_key: Path = ssh_dir / "id_ed25519.pub"

    ensure_directory(ssh_dir, owner_user=target_user)
    os.chmod(ssh_dir, 0o700)

    if private_key.exists() and public_key.exists():
        print(f"SSH-ключ уже существует: {public_key}")
        return public_key

    comment: str = f"{target_user}@{os.uname().nodename}"
    run_as_user(
        target_user,
        ["ssh-keygen", "-t", "ed25519", "-C", comment, "-f", str(private_key), "-N", ""],
    )
    print(f"SSH-ключ создан: {public_key}")
    return public_key


def setup_github_auth_interactive(repo_url: str, target_user: str) -> str:
    """
    Интерактивно настраивает доступ к GitHub по HTTPS или SSH.

    Args:
        repo_url: URL репозитория.
        target_user: Пользователь, от имени которого будет работать Git.

    Returns:
        URL репозитория, который нужно использовать для clone/pull.
    """
    print("\nНастройка доступа к GitHub:")
    print("1. HTTPS: логин + personal access token")
    print("2. SSH: ключ для добавления в GitHub")
    choice: str = input("Выберите способ авторизации [1/2]: ").strip() or "1"

    if choice == "2":
        public_key = ensure_ssh_key_for_user(target_user)
        pubkey_text: str = public_key.read_text(encoding="utf-8").strip()
        print("\nДобавьте этот публичный ключ в GitHub → Settings → SSH and GPG keys:\n")
        print(pubkey_text)
        input("\nНажмите Enter после того, как добавите ключ в GitHub...")

        if repo_url.startswith("https://github.com/"):
            ssh_url: str = repo_url.replace("https://github.com/", "git@github.com:")
            return ssh_url

        return repo_url

    github_login: str = input("GitHub логин: ").strip()
    github_token: str = getpass.getpass("GitHub personal access token: ").strip()

    authed_url: str = normalize_github_https_url(repo_url, github_login, github_token)

    if ask_yes_no("Сохранить учётные данные Git в credential store для этого пользователя?", default=False):
        run_as_user(target_user, ["git", "config", "--global", "credential.helper", "store"])

    return authed_url


def is_git_repository(path: Path) -> bool:
    """
    Проверяет, является ли директория Git-репозиторием.

    Args:
        path: Путь к директории.

    Returns:
        True, если внутри есть `.git`, иначе False.
    """
    return (path / ".git").exists()


def clone_or_update_repo(
    repo_url: str,
    dest: Path,
    branch: str,
    target_user: str,
) -> None:
    """
    Клонирует репозиторий в директорию или обновляет уже существующий.

    Args:
        repo_url: URL репозитория.
        dest: Путь, куда клонировать репозиторий.
        branch: Ветка для checkout/pull.
        target_user: Пользователь, от имени которого выполняются git-команды.

    Returns:
        None

    Raises:
        RuntimeError: Если целевая директория существует, но не является git-репозиторием.
    """
    if dest.exists() and any(dest.iterdir()) and not is_git_repository(dest):
        raise RuntimeError(
            f"Директория '{dest}' уже существует и не является git-репозиторием."
        )

    if not dest.exists():
        ensure_directory(dest.parent, owner_user=target_user)

    if not dest.exists() or not any(dest.iterdir()):
        run_as_user(
            target_user,
            ["git", "clone", "-b", branch, repo_url, str(dest)],
        )
        return

    run_as_user(target_user, ["git", "fetch", "--all"], cwd=dest)
    run_as_user(target_user, ["git", "checkout", branch], cwd=dest)
    run_as_user(target_user, ["git", "pull", "origin", branch], cwd=dest)


def detect_compose_command(target_user: str) -> list[str]:
    """
    Определяет доступную команду Docker Compose.

    Args:
        target_user: Пользователь, от имени которого проверяется compose.

    Returns:
        Список аргументов команды, например `["docker", "compose"]`
        или `["docker-compose"]`.

    Raises:
        RuntimeError: Если compose не найден.
    """
    result_plugin = run_as_user(
        target_user,
        ["docker", "compose", "version"],
        check=False,
        capture_output=True,
    )
    if result_plugin.returncode == 0:
        return ["docker", "compose"]

    result_legacy = run_as_user(
        target_user,
        ["docker-compose", "version"],
        check=False,
        capture_output=True,
    )
    if result_legacy.returncode == 0:
        return ["docker-compose"]

    raise RuntimeError(
        "Не найден ни `docker compose`, ни `docker-compose`. "
        "Проверьте установку Docker Compose."
    )


def start_containers(repo_dir: Path, target_user: str) -> None:
    """
    Запускает контейнеры через Docker Compose в директории проекта.

    Args:
        repo_dir: Директория репозитория.
        target_user: Пользователь, от имени которого запускается compose.

    Returns:
        None

    Raises:
        FileNotFoundError: Если в директории нет compose-файла.
    """
    compose_yml: Path = repo_dir / "docker-compose.yml"
    compose_yaml: Path = repo_dir / "docker-compose.yaml"

    if not compose_yml.exists() and not compose_yaml.exists():
        raise FileNotFoundError(
            f"В '{repo_dir}' не найден docker-compose.yml или docker-compose.yaml"
        )

    compose_cmd = detect_compose_command(target_user)
    run_as_user(
        target_user,
        [*compose_cmd, "up", "-d", "--build"],
        cwd=repo_dir,
    )


def parse_args() -> argparse.Namespace:
    """
    Разбирает аргументы командной строки.

    Returns:
        Пространство имён с аргументами.
    """
    parser = argparse.ArgumentParser(
        description="Интерактивный деплой GitHub-репозитория с Docker Compose."
    )
    parser.add_argument(
        "--repo",
        required=True,
        help="URL GitHub-репозитория, например https://github.com/owner/repo.git",
    )
    parser.add_argument(
        "--dest",
        required=True,
        help="Путь для размещения проекта, например /opt/myapp",
    )
    parser.add_argument(
        "--branch",
        default="main",
        help="Ветка для деплоя. По умолчанию: main",
    )
    parser.add_argument(
        "--user",
        default=os.environ.get("SUDO_USER") or os.environ.get("USER") or "ubuntu",
        help="Пользователь, от имени которого будут git и docker-команды",
    )
    return parser.parse_args()


def main() -> int:
    """
    Основная точка входа: выполняет проверку зависимостей, настройку GitHub,
    обновление репозитория и запуск контейнеров.

    Returns:
        Код завершения процесса.
    """
    args = parse_args()
    require_root()

    target_user: str = args.user
    repo_url: str = args.repo
    dest: Path = Path(args.dest).expanduser().resolve()
    branch: str = args.branch

    if not user_exists(target_user):
        raise ValueError(f"Пользователь '{target_user}' не найден в системе.")

    ensure_git_installed_interactive()
    ensure_docker_installed_interactive(target_user)
    configure_git_identity_interactive(target_user)

    effective_repo_url: str = setup_github_auth_interactive(repo_url, target_user)

    clone_or_update_repo(
        repo_url=effective_repo_url,
        dest=dest,
        branch=branch,
        target_user=target_user,
    )

    start_containers(dest, target_user)

    print("\nДеплой завершён.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nОперация прервана пользователем.")
        raise SystemExit(130)
    except Exception as exc:
        print(f"\nОшибка: {exc}", file=sys.stderr)
        raise SystemExit(1)
