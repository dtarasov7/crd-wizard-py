# CRD Wizard Py

[![Версия](https://img.shields.io/badge/version-1.0.0-blue.svg)](CHANGELOG-ru.md)

CRD Wizard Py - это TUI-приложение в одном Python-файле для просмотра Kubernetes Custom Resource Definitions и связанных Custom Resources.

Инструмент использует только стандартную библиотеку Python 3.8+ и внешний `kubectl`, поэтому работает с существующими kubeconfig, контекстами и auth-плагинами без установки Python-пакетов.

## Возможности

- Каталог всех CRD с фильтром и обновлением.
- Просмотр OpenAPI v3 schema в виде раскрываемого дерева.
- Просмотр экземпляров Custom Resource.
- Исследование ресурса как дерева, форматированного JSON и связанных Events.
- Навигация по вложенной структуре ресурсов.
- Работа с несколькими кластерами через kubeconfig contexts.
- Интеграция с k9s: генерация plugin snippet и запуск из TUI при наличии `k9s`.

## Требования

- Python 3.8 или новее.
- `kubectl` в `PATH`.
- Рабочий kubeconfig или доступ к Kubernetes из окружения.
- Опционально: `k9s` для прямой интеграции.

Сторонние Python-зависимости не требуются.

## Запуск

Запустить TUI:

```bash
./crd-wizard-py.py
```

Указать kubeconfig или context:

```bash
./crd-wizard-py.py --kubeconfig ~/.kube/config --context my-cluster
```

Открыть с фокусом на конкретном CRD или Kind:

```bash
./crd-wizard-py.py --crd alertmanagers.monitoring.coreos.com
./crd-wizard-py.py --kind Alertmanager
```

Отключить подсчет экземпляров CRD в каталоге для ускорения старта на больших кластерах:

```bash
./crd-wizard-py.py --no-counts
```

## Горячие клавиши

- `j` / `k` или стрелки: перемещение.
- `Enter`: открыть элемент или раскрыть/свернуть узел дерева.
- `Space`: раскрыть/свернуть узел дерева.
- `Tab`, `h`, `l`, стрелки влево/вправо: переключение вкладок.
- `/`: фильтр CRD.
- `r`: обновить текущий список.
- `b` или `Esc`: назад.
- `c`: выбор cluster context.
- `i`: информация о кластере.
- `K`: запустить `k9s` для текущего context/resource, если `k9s` установлен.
- `p`: показать YAML для k9s plugin.
- `?`: показать или скрыть расширенную справку.
- `q` или `Ctrl+C`: выход.

## Интеграция с k9s

Вывести plugin snippet:

```bash
./crd-wizard-py.py --print-k9s-plugin
```

Пример plugin:

```yaml
plugins:
  crd-wizard-py:
    shortCut: Shift-W
    description: CRD Wizard Py
    dangerous: false
    scopes:
      - crds
    command: python3
    background: false
    confirm: false
    args:
      - /path/to/crd-wizard-py.py
      - --kind
      - $COL-KIND
```

## Тестовые данные

Готовые данные для kind находятся в `test-data/kind/`.

```bash
kind create cluster --name crd-wizard-lab --config test-data/kind/kind-two-node.yaml
test-data/kind/load-test-data.sh kind-crd-wizard-lab
./crd-wizard-py.py --context kind-crd-wizard-lab
```

Полный чеклист проверки режимов TUI описан в `test-data/kind/README-ru.md`.

## Примечания

CRD Wizard Py использует `kubectl -o json` как транспорт к Kubernetes API. Это делает реализацию переносимой и не требует Kubernetes Python client.

Для кластеров с большим количеством CRD или медленными ответами API используйте `--no-counts`, чтобы не считать экземпляры Custom Resource при загрузке каталога.

## Автор

**Tarasov Dmitry**
- Email: dtarasov7@gmail.com

## Атрибуция
Части этого кода были сгенерированы с помощью AI
