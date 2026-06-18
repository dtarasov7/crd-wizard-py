# Тестовые данные для kind

Этот каталог содержит данные для проверки всех основных режимов `crd-wizard-py.py` в тестовом kind-кластере.

## Что входит

- `kind-two-node.yaml` - конфигурация kind-кластера из двух узлов: control-plane и worker.
- `00-namespaces.yaml` - namespace `crd-wizard-lab` и `crd-wizard-ops`.
- `10-crds.yaml` - три CRD:
  - `Widget` - namespaced CRD с глубокой OpenAPI-схемой, массивами, enum, map и статусом.
  - `ClusterSetting` - cluster-scoped CRD для проверки ресурсов без namespace.
  - `Runbook` - namespaced CRD без экземпляров для проверки пустого списка CR.
- `20-crs.yaml` - пять Custom Resource:
  - три `Widget` в двух namespace;
  - два cluster-scoped `ClusterSetting`.
- `load-test-data.sh` - применяет данные в правильном порядке и создает Events с настоящими UID ресурсов.
- `unload-test-data.sh` - удаляет тестовые данные.

## Создать двухузловой kind-кластер

```bash
kind create cluster --name crd-wizard-lab --config test-data/kind/kind-two-node.yaml
```

Контекст такого кластера обычно называется `kind-crd-wizard-lab`.

## Загрузить данные

В текущий kubectl context:

```bash
test-data/kind/load-test-data.sh
```

В конкретный context:

```bash
test-data/kind/load-test-data.sh kind-crd-wizard-lab
```

## Запустить TUI

```bash
./crd-wizard-py.py --context kind-crd-wizard-lab
```

## Что проверить в TUI

- Каталог CRD: должны быть видны `Widget`, `ClusterSetting`, `Runbook`.
- Фильтр `/`: попробуйте `widget`, `cluster`, `runbook`.
- `Widget` -> вкладка `Schema`: раскройте вложенные поля `spec.network`, `spec.placement`, `status.conditions`.
- `Widget` -> вкладка `Instances`: должны быть `api-gateway`, `payments`, `batch-worker`.
- Откройте `payments`: во вкладке `Resource Tree` видны вложенные `spec` и `status`.
- В `payments` откройте вкладку `Events`: должно быть событие `BackendUnavailable`.
- Откройте `ClusterSetting`: проверьте cluster-scoped CR без namespace.
- Откройте `Runbook`: вкладка `Instances` должна показать пустой список.
- Нажмите `c`: откроется список kubeconfig contexts.
- Нажмите `p`: откроется YAML для k9s plugin.
- Нажмите `K`: при установленном `k9s` будет попытка открыть k9s на текущем ресурсе.

## Проверка несколькими кластерами

Для проверки переключения между несколькими context можно создать второй kind-кластер:

```bash
kind create cluster --name crd-wizard-lab-2 --config test-data/kind/kind-two-node.yaml
test-data/kind/load-test-data.sh kind-crd-wizard-lab-2
```

После этого в TUI нажмите `c` и переключайтесь между `kind-crd-wizard-lab` и `kind-crd-wizard-lab-2`.

## Удалить данные

```bash
test-data/kind/unload-test-data.sh kind-crd-wizard-lab
```

Удалить сам kind-кластер:

```bash
kind delete cluster --name crd-wizard-lab
```
