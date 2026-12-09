from __future__ import annotations

from dataclasses import dataclass, field
import os
from common.os import SystemProbe


@dataclass
class KubeConstant:
    # kubernetes ecosystem components version
    v_docker: str = field(default="28.5.2", metadata={
        "refer_bin": "https://docs.docker.com/engine/install/binaries/",
        "refer_docs": "https://docs.docker.com/engine/release-notes/28/",
        "description": "Engine 28.5.2 (28.x latest stable); CLI plugins paired via v_docker_compose / v_docker_buildx",
    })
    v_docker_compose: str = field(default="2.40.3", metadata={
        "refer_github": "https://github.com/docker/compose/releases",
        "description": "Compose v2 CLI plugin paired with Engine 28.5.x (not v5.x, which targets Engine 29)",
    })
    v_docker_buildx: str = field(default="0.29.1", metadata={
        "refer_github": "https://github.com/docker/buildx/releases",
        "description": "Buildx CLI plugin paired with Engine 28.5.x (docker-ce packaging release train)",
    })
    v_docker_registry: str = field(default="2", metadata={
        "refer_hub": "https://hub.docker.com/_/registry",
        "refer_docs": "https://distribution.github.io/distribution/"
    })
    # Required when CONTAINER_RUNTIME=docker on K8s >=1.24 (dockershim removed).
    # Official: https://github.com/Mirantis/cri-dockerd
    v_cri_dockerd: str = field(default="0.4.10", metadata={
        "refer_github": "https://github.com/Mirantis/cri-dockerd/releases",
        "description": "cri-dockerd CRI shim for dockerd; pairs with Engine 28.x over CRI v1",
    })
    v_kubeauto: str = field(default="v0.1.12", metadata={
        "refer_github": "https://github.com/brinnatt"
    })
    v_talkedu_registry: str = field(default="hub.talkedu.cn/kubeauto", metadata={
        "description": (
            "CN private registry for brinnatt/* images. "
            "Pull order: hub.talkedu.cn/kubeauto/<name> first, then Docker Hub brinnatt/<name>. "
            "CI dual-push path must stay hub.talkedu.cn/kubeauto/<name>:<tag> across all dockerfile projects."
        ),
    })
    v_ansible_core: str = field(default="2.18.6", metadata={
        "refer_docs": "https://docs.ansible.com/ansible/latest/reference_appendices/release_and_maintenance.html",
        "refer_runner": "https://ansible.readthedocs.io/projects/runner/en/stable/intro/",
        "description": (
            "Containerized execution fallback for targets outside the native "
            "control package's Python support range; CI dual-pushed by ext-images."
        ),
    })
    v_ansible_core_py314: str = field(default="2.20.9")
    v_k8s_bin: str = field(default="v1.36.6", metadata={
        "refer_all": "https://kubernetes.io/releases/download/",
        "refer_bin": "https://www.downloadkubernetes.com/",
        "refer_old": "https://github.com/kubernetes/kubernetes/tree/master/CHANGELOG",
    })
    v_extra_bin: str = field(default="1.17.1", metadata={
        "refer_github": "https://github.com/brinnatt/dockerfile-kubeauto-ext-bin",
        "description": (
            "ext-bin pack tag; includes containerd/crictl/nerdctl/helm and the "
            "Docker Compose, Buildx, cri-dockerd runtime artifacts."
        ),
    })
    v_extra_bin_sp1: str = field(default="1.3.1", metadata={
        "refer_github": "https://github.com/brinnatt/dockerfile-kubeauto-ext-bin-sp1",
        "description": "Supplement package pulled into kubeauto-ext-bin build",
    })
    # Component inventory of v_extra_bin; checked against its Dockerfile by
    # test_six_repo_version_sync. These describe the pack, not installed binaries.
    v_etcd: str = field(default="v3.6.16")
    v_containerd: str = field(default="2.3.7")
    v_runc: str = field(default="v1.5.2")
    v_cni_plugins: str = field(default="v1.8.0")
    v_helm: str = field(default="v3.19.0")
    v_crictl: str = field(default="v1.34.0")
    # Docker-compatible CLI for containerd; shipped via ext-bin (minimal), installed by roles/containerd.
    # v2.4.2 supports containerd >=1.7; includes the default HTTPS port login fix (#5128).
    v_nerdctl: str = field(default="2.4.2", metadata={
        "refer_github": "https://github.com/containerd/nerdctl/releases",
        "description": "nerdctl with equivalent registry host authentication fix; minimal tarball only",
    })
    v_harbor: str = field(default="v2.16.0", metadata={
        "refer_image": "https://github.com/goharbor/harbor/releases/tag/v2.16.0",
        "description": "Official GA offline installer for linux/amd64 and linux/arm64"
    })
    # Pack / component image pins (brinnatt/* dual-publish tags)
    v_kube_state_metrics: str = field(default="v2.18.0", metadata={
        "refer_github": "https://github.com/kubernetes/kube-state-metrics/releases/tag/v2.18.0",
    })
    v_webhook_certgen: str = field(default="v1.6.9")
    v_prometheus_operator: str = field(default="v0.93.0", metadata={
        "refer_github": "https://github.com/prometheus-operator/prometheus-operator/releases/tag/v0.93.0",
    })
    v_prometheus_config_reloader: str = field(default="v0.93.0")
    v_prometheus: str = field(default="v3.13.1-distroless", metadata={
        "refer_github": "https://github.com/prometheus/prometheus/releases/tag/v3.13.1",
    })
    v_alertmanager: str = field(default="v0.33.1", metadata={
        "refer_github": "https://github.com/prometheus/alertmanager/releases/tag/v0.33.1",
    })
    v_node_exporter: str = field(default="v1.12.1", metadata={
        "refer_github": "https://github.com/prometheus/node_exporter/releases/tag/v1.12.1",
    })
    v_grafana: str = field(default="13.1.1", metadata={
        "refer_github": "https://github.com/grafana/grafana/releases/tag/v13.1.1",
    })
    v_busybox: str = field(default="1.37", metadata={
        "refer_hub": "https://hub.docker.com/_/busybox",
        "description": "Pinned official BusyBox init image required by Grafana persistence setup.",
    })
    v_k8s_sidecar: str = field(default="1.30.5")
    v_prometheus_admission_webhook: str = field(default="v0.93.0")
    v_prometheus_webhook_certgen: str = field(default="1.8.5")
    v_thanos: str = field(default="v0.41.0", metadata={
        "refer_github": "https://github.com/thanos-io/thanos/releases/tag/v0.41.0",
    })
    v_prometheus_adapter: str = field(default="v0.12.0", metadata={
        "refer_github": "https://github.com/kubernetes-sigs/prometheus-adapter/releases/tag/v0.12.0",
    })
    v_blackbox_exporter: str = field(default="v0.27.0", metadata={
        "refer_github": "https://github.com/prometheus/blackbox_exporter/releases/tag/v0.27.0",
    })
    # Logging production baseline.  The ECK manifests and Helm charts are
    # vendored and checksum-gated by the logging artifact branch.
    v_eck_operator: str = field(default="3.5.0", metadata={
        "refer_docs": "https://www.elastic.co/docs/deploy-manage/deploy/cloud-on-k8s/install-using-yaml-manifest-quickstart",
    })
    v_elasticsearch: str = field(default="9.5.1", metadata={
        "refer_docs": "https://www.elastic.co/docs/deploy-manage/deploy/cloud-on-k8s/elasticsearch-deployment-quickstart",
    })
    v_kibana: str = field(default="9.5.1")
    # Business Elasticsearch is an independent consumer of the shared ECK.
    # Do not upgrade the delivered logging stack through these pins.
    v_business_elasticsearch: str = field(default="9.5.6")
    v_elasticsearch_upgrade_source: str = field(default="9.5.5")
    v_elasticsearch_exporter: str = field(default="v1.11.0")
    v_elasticsearch_client: str = field(default="9.5.1-kubeauto.1")
    v_elasticsearch_rally: str = field(default="2.13.0-kubeauto.1")
    v_fluent_bit: str = field(default="5.1.1", metadata={
        "refer_docs": "https://docs.fluentbit.io/manual",
    })
    v_logstash: str = field(default="9.5.1")
    v_loki_chart: str = field(default="18.9.0")
    v_loki: str = field(default="3.7.6")
    v_alloy_chart: str = field(default="1.11.1")
    v_alloy: str = field(default="1.18.1")
    v_ingress_nginx_controller: str = field(default="v1.15.1")
    v_envoy_gateway: str = field(default="v1.10.0")
    v_envoy_proxy: str = field(default="distroless-v1.40.2")
    v_gateway_api: str = field(default="v1.6.3")
    v_traefik: str = field(default="v3.7.21")
    v_traefik_chart: str = field(default="43.1.0")
    # v1.3.1: Node 20 + pinned json-server@0.17.4 (v1.3.0 used Node 18.10 + unpinned npm → CrashLoop)
    v_json_mock: str = field(default="v1.3.1")
    v_alpine_curl: str = field(default="v7.85.0")
    v_snapshot_controller: str = field(default="v8.3.0")
    v_csi_node_driver_registrar: str = field(default="v2.13.0")
    v_csi_provisioner: str = field(default="v5.2.0")
    v_csi_resizer: str = field(default="v1.11.2")
    v_csi_snapshotter: str = field(default="v7.0.0")
    v_ceph: str = field(default="20.2.4", metadata={
        "refer_docs": "https://docs.ceph.com/en/tentacle/",
        "refer_github": "https://github.com/ceph/ceph/releases/tag/v20.2.4",
        "description": "Ceph Tentacle security and bug-fix baseline managed by cephadm",
    })
    v_ceph_upgrade_source: str = field(default="20.2.3")
    v_cephadm_sha256: str = field(
        default="5b78c8d5772ef7c5c8619dac6ee0b36716b829338ea7a11c9f2b896626ab354f"
    )
    v_ceph_csi: str = field(default="v3.17.2", metadata={
        "refer_github": "https://github.com/ceph/ceph-csi/releases/tag/v3.17.2",
        "description": "GA RBD/CephFS CSI release tested upstream with Kubernetes 1.34-1.36",
    })
    v_ceph_csi_registrar: str = field(default="v2.16.0")
    v_ceph_csi_provisioner: str = field(default="v6.2.0")
    v_ceph_csi_attacher: str = field(default="v4.11.0")
    v_ceph_csi_resizer: str = field(default="v2.1.0")
    v_ceph_csi_snapshotter: str = field(default="v8.5.0")
    v_longhorn: str = field(default="1.12.2", metadata={
        "refer_github": "https://github.com/longhorn/longhorn/releases/tag/v1.12.2",
        "description": "Independent Longhorn V1 storage; does not replace middleware test fixtures",
    })
    v_longhorn_upgrade_source: str = field(default="1.12.1")
    v_longhorn_snapshot_controller: str = field(default="v8.6.0")

    @staticmethod
    def longhorn_image_tags(version):
        """Pinned Chart composition plus the reviewed target IM TLS correction."""
        if version not in ("1.12.0", "1.12.1", "1.12.2"):
            raise ValueError("Unsupported Longhorn version")
        target = version != "1.12.0"
        tags = {"longhorn-" + name: "v" + version for name in (
            "engine", "manager", "ui", "instance-manager", "share-manager", "backing-image-manager")}
        tags.update({
            "longhorn-support-bundle-kit": "v0.0.92" if target else "v0.0.86",
            "longhorn-csi-attacher": "v4.12.0",
            "longhorn-csi-provisioner": "v5.3.0" if target else "v5.3.0-20260514",
            "longhorn-csi-node-driver-registrar": "v2.17.0",
            "longhorn-csi-resizer": "v2.2.1" if target else "v2.1.0-20260514",
            "longhorn-csi-snapshotter": "v8.6.0" if target else "v8.5.0-20260514",
            "longhorn-livenessprobe": "v2.19.0",
        })
        if target:
            tags["longhorn-instance-manager"] = "v1.12.1-kubeauto.3"
            tags["longhorn-manager"] = "v1.12.1-kubeauto.2"
        if version == "1.12.2":
            tags.update({
                "longhorn-manager": "v1.12.2-kubeauto.1",
                "longhorn-instance-manager": "v1.12.2-kubeauto.1",
                "longhorn-support-bundle-kit": "v1.0.5",
                "longhorn-csi-attacher": "v4.13.0-20261028",
                "longhorn-csi-provisioner": "v5.3.0-20261028",
                "longhorn-csi-node-driver-registrar": "v2.18.0-20261028",
                "longhorn-csi-resizer": "v2.3.0-20261028",
                "longhorn-csi-snapshotter": "v8.7.0-20261028",
                "longhorn-livenessprobe": "v2.20.0-20261028",
            })
        return tags

    @property
    def k8s_bin_pack_tags(self):
        """k8s-bin image tags published by pack CI (includes current default)."""
        return (self.v_k8s_bin,)
    v_calico: str = field(default="v3.32.4", metadata={
        "refer_github": "https://github.com/projectcalico/calico",
        "refer_docs": "https://docs.tigera.io/calico/latest/about/"
    })
    v_coredns: str = field(default="1.15.0", metadata={
        "refer_github": "https://github.com/coredns/coredns",
        "refer_docs": "https://coredns.io/"
    })
    v_dnsnodecache: str = field(default="1.26.8", metadata={
        "refer_github": "https://github.com/kubernetes/kubernetes/blob/master/cluster/addons/dns/nodelocaldns/nodelocaldns.yaml",
        "refer_docs": "https://kubernetes.io/docs/tasks/administer-cluster/nodelocaldns/"
    })
    v_dashboard: str = field(default="7.14.0", metadata={
        "refer_github": "https://github.com/kubernetes/dashboard",
    })
    v_dashboardmetricsscraper: str = field(default="1.2.2", metadata={
        "refer_github": "https://github.com/kubernetes-sigs/dashboard-metrics-scraper"
    })
    v_metricsserver: str = field(default="v0.9.1", metadata={
        "refer_github": "https://github.com/kubernetes-sigs/metrics-server",
        "refer_docs": "https://kubernetes-sigs.github.io/metrics-server/"
    })
    v_pause: str = field(default="3.10", metadata={
        "refer_github": "https://github.com/kubernetes/kubernetes/tree/master/build/pause",
        "refer_none_official_docs": "https://k8s.iswbm.com/c02/p02_learn-kubernetes-pod-via-pause-container.html"
    })
    v_flannel: str = field(default="v0.28.10", metadata={
        "refer_github": "https://github.com/flannel-io/flannel/releases",
        "description": "Pinned stable v0.28.10; exact image mapping is maintained in the image catalog",
    })
    v_flannel_cni: str = field(default="v1.9.1-flannel3", metadata={
        "refer_github": "https://github.com/flannel-io/flannel-cni-plugin/releases",
    })
    v_cilium: str = field(default="v1.20.4", metadata={
        "refer_github": "https://github.com/cilium/cilium/releases",
        "refer_docs": "https://docs.cilium.io/en/stable/network/kubernetes/compatibility/",
        "description": "Pinned stable v1.20.4; upstream tested Kubernetes 1.33-1.36",
    })
    v_cilium_hubble_ui: str = field(default="v0.13.6", metadata={
        "refer_github": "https://github.com/cilium/hubble-ui/releases",
        "refer_quay": "https://quay.io/repository/cilium/hubble-ui?tab=tags",
        "description": (
            "Hubble UI v0.13.5 paired with Cilium 1.19.x per upstream chart. "
            "Official images are on quay.io/cilium/* (not docker.io/cilium for this tag)."
        ),
    })
    v_kuberouter: str = field(default="v2.12.0", metadata={
        "refer_github": "https://github.com/cloudnativelabs/kube-router"
    })
    v_kubeovn: str = field(default="v1.17.1", metadata={
        "refer_github": "https://github.com/kubeovn/kube-ovn"
    })
    v_localpathprovisioner: str = field(default="v0.0.37", metadata={
        "refer_github": "https://github.com/rancher/local-path-provisioner"
    })
    v_nfsprovisioner: str = field(default="v4.0.2", metadata={
        "refer_github": "https://github.com/kubernetes-sigs/nfs-subdir-external-provisioner"
    })
    v_promchart: str = field(default="88.0.0", metadata={
        "refer_github": "https://github.com/prometheus/prometheus",
        "refer_docs": "https://prometheus.io/",
        "refer_helm": "https://github.com/prometheus-community/helm-charts/tree/main/charts/kube-prometheus-stack"
    })
    v_miniooperator: str = field(default="7.1.1", metadata={
        "refer_docs": "https://docs.min.io/enterprise/aistor-object-store/installation/kubernetes/"
    })
    v_openebs: str = field(default="4.3.2", metadata={
        "refer_docs": "https://openebs.io/docs/quickstart-guide/installation",
    })
    v_ingressnginx: str = field(default="4.15.1", metadata={
        "refer_docs": "https://kubernetes.github.io/ingress-nginx/deploy/",
    })
    v_pxc_operator: str = field(default="1.20.0", metadata={
        "refer_github": "https://github.com/percona/percona-xtradb-cluster-operator/releases/tag/v1.20.0",
        "refer_docs": "https://docs.percona.com/percona-operator-for-mysql/pxc/",
        "description": "GA Percona Operator for MySQL based on PXC",
    })
    v_pxc: str = field(default="8.4.8-8.1")
    v_pxc_xtrabackup: str = field(default="8.4.0-5.1")
    v_pxc_haproxy: str = field(default="2.8.18-1")
    v_pxc_fluentbit: str = field(default="5.0.6-1")
    v_pxc_operator_chart_sha256: str = field(
        default="b8bff81d0f9691b1e495f958fba1bb268e48838cf548adf6ae6570ea0e0059cf"
    )
    v_strimzi_operator: str = field(default="1.2.0", metadata={
        "refer_github": "https://github.com/strimzi/strimzi-kafka-operator/releases/tag/1.2.0",
        "refer_docs": "https://strimzi.io/docs/operators/1.2.0/",
        "description": "Stable Strimzi release supporting Kafka 4.3.1 and Kubernetes 1.30-1.36",
    })
    v_kafka: str = field(default="4.3.1", metadata={
        "refer_docs": "https://kafka.apache.org/43/",
        "description": "Current supported Apache Kafka 4.3 bugfix release; KRaft only",
    })
    v_kafka_metadata: str = field(default="4.3-IV0")
    v_strimzi_drain_cleaner: str = field(default="1.6.1", metadata={
        "refer_github": "https://github.com/strimzi/drain-cleaner/releases/tag/1.6.1",
    })
    v_strimzi_operator_chart_sha256: str = field(
        default="0f8a50b2f19bd99482f9fd6e17cf42902f72f9e594a136813ac3f0b7af422efd"
    )
    v_strimzi_drain_cleaner_chart_sha256: str = field(
        default="ce84b8ddcd105f1b10d085fe69ed0d9185f798d009de3fba967386af2b8f6fdd"
    )
    # Official tested MongoDB composition (Operator v1.23.1 deploy/cr.yaml).
    v_mongodb_operator: str = field(default="1.23.1")
    v_mongodb_operator_chart: str = field(default="1.23.2")
    v_mongodb_operator_chart_sha256: str = field(
        default="80e629dc31f8cfe2615a5efb8b0d1d2ed418f25e8c0b168f981412c8594a07e9"
    )
    v_mongodb: str = field(default="8.0.32-14")
    v_mongodb_backup: str = field(default="2.15.0")
    v_mongodb_fluentbit: str = field(default="5.1.2-1")
    v_mongodb_exporter: str = field(default="0.53.0")

    # Redis middleware baseline.  Redis 8 is distributed under the
    # AGPLv3/RSALv2/SSPLv1 tri-license; the product path selects AGPLv3.
    v_redis_operator: str = field(default="0.27.0", metadata={
        "refer_github": "https://github.com/OT-CONTAINER-KIT/redis-operator/releases/tag/v0.27.0",
        "refer_docs": "https://redis-operator.opstree.dev/",
        "description": "OpsTree Redis Operator supporting standalone, replication, Sentinel and Cluster",
    })
    v_redis_operator_image: str = field(default="0.27.0-kubeauto.2", metadata={
        "description": "Pinned v0.27.0 source build with opt-in protected RedisCluster lifecycle",
    })
    v_redis: str = field(default="8.10.2", metadata={
        "refer_github": "https://github.com/redis/redis/releases/tag/8.10.2",
        "refer_docs": "https://redis.io/docs/latest/",
        "description": "Redis Open Source security patch release; AGPLv3 delivery profile",
    })
    v_redis_cluster_image: str = field(default="8.10.2-kubeauto.1", metadata={
        "description": "Redis 8.10.2 ASM takeover state refresh; Cluster-only pinned source build",
    })
    v_redis_exporter: str = field(default="v1.93.0", metadata={
        "refer_github": "https://github.com/oliver006/redis_exporter/releases/tag/v1.93.0",
        "description": "Redis Exporter pinned monitoring image",
    })
    v_redis_operator_chart_sha256: str = field(
        default="4eabe2cde88657f8b7b21c2ec5ddafa3a305d35c9877021f9be89ac3beeb0f7f"
    )

    # path for storing some important files
    BASE_PATH: str = field(default="/usr/local/kubeauto", metadata={
        "description": "This basic path stores all kubeauto files"
    })
    IMAGE_DIR: str = field(default="/usr/local/kubeauto/down", metadata={
        "description": "This path stores image files"
    })
    KUBE_BIN_DIR: str = field(default="/usr/local/kubeauto/kube-bin", metadata={
        "description": "This path stores binaries"
    })
    EXTRA_BIN_DIR: str = field(default="/usr/local/kubeauto/extra-bin", metadata={
        "description": "This path stores extra binaries"
    })
    DOCKER_BIN_DIR: str = field(default="/usr/local/kubeauto/docker-bin", metadata={
        "description": "This path stores docker binaries"
    })
    DOCKER_PROXY_DIR: str = field(default="/etc/systemd/system/docker.service.d", metadata={
        "description": "This path is used to configure docker proxies"
    })
    SYS_BIN_DIR: str = field(default="/usr/local/bin", metadata={
        "description": "This path stores system binaries symlink to k8s real binaries"
    })

    # path specifically for storing app data
    BASE_DATA_PATH: str = field(default="/data", metadata={
        "description": "This path stores app data"
    })

    # path specifically for storing temporary files removed after copied to somewhere
    TEMP_PATH: str = field(default="/tmp", metadata={
        "description": "This path stores temporary binaries"
    })

    def __post_init__(self):
        """用于 @dataclass 自动生成的 __init__ 后执行额外逻辑"""
        base_override = os.environ.get("KUBEAUTO_BASE_PATH")
        if base_override:
            self.BASE_PATH = base_override.rstrip("/")
            self.IMAGE_DIR = f"{self.BASE_PATH}/down"
            self.KUBE_BIN_DIR = f"{self.BASE_PATH}/kube-bin"
            self.EXTRA_BIN_DIR = f"{self.BASE_PATH}/extra-bin"
            self.DOCKER_BIN_DIR = f"{self.BASE_PATH}/docker-bin"
        self.arch = SystemProbe().system_info["machine"]

    def docker_bin_url(self, version):
        url = f"https://repo.huaweicloud.com/docker-ce/linux/static/stable/{self.arch}/docker-{version}.tgz"
        return url

    @property
    def docker_runtime_artifact_image(self) -> str:
        """Dual-pushed ext-bin image carrying Docker CLI plugins and cri-dockerd."""
        return f"brinnatt/kubeauto-ext-bin:{self.v_extra_bin}"

    @property
    def ansible_execution_image(self) -> str:
        """Dual-pushed Ansible execution environment used only when required."""
        return f"brinnatt/ansible:{self.v_ansible_core}"

    @property
    def ansible_py314_execution_image(self) -> str:
        """Dual-pushed execution environment for Python 3.14 targets."""
        return f"brinnatt/ansible:{self.v_ansible_core_py314}"

    def nerdctl_bin_url(self, version: str | None = None) -> str:
        """Upstream minimal nerdctl tarball (amd64/arm64); packaged into ext-bin."""
        ver = (version or self.v_nerdctl).lstrip("v")
        arch = "amd64" if self.arch in ("x86_64", "amd64") else "arm64"
        return (
            f"https://github.com/containerd/nerdctl/releases/download/v{ver}/"
            f"nerdctl-{ver}-linux-{arch}.tar.gz"
        )

    @property
    def component_images(self):
        """Extra component images for `kubecli download -E <component>`.

        All entries must be brinnatt/<name>:<tag> so pull order is:
          1. hub.talkedu.cn/kubeauto/<name>:<tag>
          2. Docker Hub brinnatt/<name>:<tag>
        Roles deploy from registry.talkschool.cn:5000/brinnatt/<name>:<tag>.
        """
        return {
            "cilium": [
                f"brinnatt/cilium:{self.v_cilium}",
                f"brinnatt/cilium-operator-generic:{self.v_cilium}",
            ],
            # Optional: enable with cilium_hubble_enabled / cilium_hubble_ui_enabled
            "cilium-hubble": [
                f"brinnatt/hubble-relay:{self.v_cilium}",
                f"brinnatt/hubble-ui-backend:{self.v_cilium_hubble_ui}",
                f"brinnatt/hubble-ui:{self.v_cilium_hubble_ui}",
            ],
            "flannel": [
                f"brinnatt/flannel:{self.v_flannel}",
                f"brinnatt/flannel-cni-plugin:{self.v_flannel_cni}",
            ],
            "dashboard": [
                "brinnatt/dashboard-api:1.14.0",
                "brinnatt/dashboard-auth:1.4.0",
                f"brinnatt/dashboard-metrics-scraper:{self.v_dashboardmetricsscraper}",
                "brinnatt/dashboard-web:1.7.0",
                "brinnatt/kong:3.9",
            ],
            "minio": [
                f"brinnatt/minio-operator:v{self.v_miniooperator}",
                "brinnatt/minio-operator-sidecar:v7.0.1",
                "brinnatt/minio:RELEASE.2025-04-08T15-41-24Z",
            ],
            "nacos": [
                "brinnatt/nacos-server:v2.4.3",
                "brinnatt/nacos-peer-finder-plugin:1.1",
            ],
            "openebs": [
                f"brinnatt/openebs-kubectl:{self.v_k8s_bin.lstrip('v')}",
                # OpenEBS umbrella chart 4.3.2 ships localpv-provisioner image 4.3.0 (no :4.3.2 tag upstream).
                "brinnatt/provisioner-localpv:4.3.0",
                "brinnatt/linux-utils:4.2.0",
                "brinnatt/lvm-driver:1.7.0",
                f"brinnatt/csi-node-driver-registrar:{self.v_csi_node_driver_registrar}",
                f"brinnatt/csi-resizer:{self.v_csi_resizer}",
                f"brinnatt/csi-snapshotter:{self.v_csi_snapshotter}",
                f"brinnatt/csi-provisioner:{self.v_csi_provisioner}",
                f"brinnatt/snapshot-controller:{self.v_snapshot_controller}",
            ],
            "longhorn": sorted({
                f"brinnatt/{name}:{tag}"
                for version in (self.v_longhorn, self.v_longhorn_upgrade_source)
                for name, tag in self.longhorn_image_tags(version).items()
            } | {f"brinnatt/snapshot-controller:{self.v_longhorn_snapshot_controller}"}),
            "ceph": [
                f"brinnatt/ansible:{self.v_ansible_core_py314}",
                f"brinnatt/ceph:v{self.v_ceph}",
                f"brinnatt/ceph:v{self.v_ceph_upgrade_source}",
                f"brinnatt/cephcsi:{self.v_ceph_csi}",
                f"brinnatt/csi-node-driver-registrar:{self.v_ceph_csi_registrar}",
                f"brinnatt/csi-provisioner:{self.v_ceph_csi_provisioner}",
                f"brinnatt/csi-attacher:{self.v_ceph_csi_attacher}",
                f"brinnatt/csi-resizer:{self.v_ceph_csi_resizer}",
                f"brinnatt/csi-snapshotter:{self.v_ceph_csi_snapshotter}",
                "brinnatt/ceph-prometheus:v3.6.0",
                "brinnatt/ceph-alertmanager:v0.28.1",
                "brinnatt/ceph-node-exporter:v1.9.1",
                "brinnatt/ceph-grafana:12.3.1",
                "brinnatt/minio-mc:RELEASE.2025-04-08T15-39-49Z",
                f"brinnatt/busybox:{self.v_busybox}",
                f"brinnatt/json-mock:{self.v_json_mock}",
            ],
            "rocketmq": [
                "brinnatt/rocketmq-operator:latest",
                "brinnatt/rocketmq-broker:4.5.0-alpine-operator-0.3.0",
                "brinnatt/rocketmq-nameserver:4.5.0-alpine-operator-0.3.0",
                "brinnatt/rocketmq-console:2.0.0",
            ],
            "ingress-nginx": [
                f"brinnatt/ingress-nginx-controller:{self.v_ingress_nginx_controller}",
                f"brinnatt/kube-webhook-certgen:{self.v_webhook_certgen}",
            ],
            "envoy-gateway": [
                f"brinnatt/envoy-gateway:{self.v_envoy_gateway}",
                f"brinnatt/envoy:{self.v_envoy_proxy}",
            ],
            "traefik": [f"brinnatt/traefik:{self.v_traefik}"],
            "kube-ovn": [
                f"brinnatt/kube-ovn:{self.v_kubeovn}",
            ],
            "kube-router": [
                f"brinnatt/kube-router:{self.v_kuberouter}",
            ],
            "local-path-provisioner": [
                f"brinnatt/local-path-provisioner:{self.v_localpathprovisioner}",
                f"brinnatt/busybox:{self.v_busybox}",
            ],
            "network-check": [
                f"brinnatt/json-mock:{self.v_json_mock}",
                f"brinnatt/alpine-curl:{self.v_alpine_curl}",
            ],
            "nfs-provisioner": [
                f"brinnatt/nfs-subdir-external-provisioner:{self.v_nfsprovisioner}",
            ],
            "prometheus": [
                f"brinnatt/kube-state-metrics:{self.v_kube_state_metrics}",
                # Chart 75.7.0's upgrade hook uses the official ingress-nginx
                # certgen contract (update RBAC); chart 88.0.0 uses 1.8.5
                # and patch RBAC. Keep the baseline artifact available for
                # the isolated cross-version delivery gate.
                f"brinnatt/kube-webhook-certgen:{self.v_webhook_certgen}",
                f"brinnatt/prometheus-webhook-certgen:{self.v_prometheus_webhook_certgen}",
                f"brinnatt/prometheus-admission-webhook:{self.v_prometheus_admission_webhook}",
                f"brinnatt/grafana:{self.v_grafana}",
                f"brinnatt/busybox:{self.v_busybox}",
                f"brinnatt/k8s-sidecar:{self.v_k8s_sidecar}",
                f"brinnatt/prometheus-config-reloader:{self.v_prometheus_config_reloader}",
                f"brinnatt/prometheus-operator:{self.v_prometheus_operator}",
                f"brinnatt/alertmanager:{self.v_alertmanager}",
                f"brinnatt/node-exporter:{self.v_node_exporter}",
                f"brinnatt/prometheus:{self.v_prometheus}",
            ],
            # Optional example receiver (roles/cluster-addon/templates/prometheus/dingtalk-webhook.yaml)
            # v0.3.0 is Docker Schema 1 (rejected by modern buildx); upstream stable is v2.1.0.
            "prometheus-dingtalk": [
                "brinnatt/prometheus-webhook-dingtalk:v2.1.0",
            ],
            "prometheus-optional": [
                f"brinnatt/thanos:{self.v_thanos}",
                f"brinnatt/prometheus-adapter:{self.v_prometheus_adapter}",
                f"brinnatt/blackbox-exporter:{self.v_blackbox_exporter}",
            ],
            "elasticsearch": [
                f"brinnatt/eck-operator:{self.v_eck_operator}",
                f"brinnatt/elasticsearch:{self.v_business_elasticsearch}",
                f"brinnatt/kibana:{self.v_business_elasticsearch}",
                f"brinnatt/elasticsearch-exporter:{self.v_elasticsearch_exporter}",
                f"brinnatt/elasticsearch-client:{self.v_elasticsearch_client}",
            ],
            "elasticsearch-smartcn": ["brinnatt/elasticsearch-smartcn:9.5.6-kubeauto.1"],
            "elasticsearch-qualification": [
                "brinnatt/eck-operator:3.4.1",
                f"brinnatt/elasticsearch:{self.v_elasticsearch_upgrade_source}",
                f"brinnatt/kibana:{self.v_elasticsearch_upgrade_source}",
                f"brinnatt/elasticsearch-rally:{self.v_elasticsearch_rally}",
            ],
            "logging-efk": [
                f"brinnatt/eck-operator:{self.v_eck_operator}",
                f"brinnatt/elasticsearch:{self.v_elasticsearch}",
                f"brinnatt/kibana:{self.v_kibana}",
                f"brinnatt/fluent-bit:{self.v_fluent_bit}",
                f"brinnatt/logstash:{self.v_logstash}",
            ],
            "logging-loki": [
                f"brinnatt/loki:{self.v_loki}",
                f"brinnatt/alloy:{self.v_alloy}",
                "brinnatt/loki-gateway:1.31-alpine",
                f"brinnatt/access-log-exporter:0.4.11",
                f"brinnatt/loki-canary:{self.v_loki}",
                "brinnatt/memcached:1.6.45-alpine",
                "brinnatt/memcached-exporter:v0.17.0",
                "brinnatt/k8s-sidecar:2.10.1",
                "brinnatt/prometheus-config-reloader:v0.91.0",
                "brinnatt/minio-mc:RELEASE.2025-04-08T15-39-49Z",
            ],
            "mysql": [
                f"brinnatt/percona-xtradb-cluster-operator:{self.v_pxc_operator}",
                f"brinnatt/percona-xtradb-cluster:{self.v_pxc}",
                f"brinnatt/percona-xtrabackup:{self.v_pxc_xtrabackup}",
                f"brinnatt/percona-haproxy:{self.v_pxc_haproxy}",
                f"brinnatt/percona-fluentbit:{self.v_pxc_fluentbit}",
            ],
            "kafka": [
                f"brinnatt/strimzi-operator:{self.v_strimzi_operator}",
                f"brinnatt/strimzi-kafka:{self.v_strimzi_operator}-kafka-{self.v_kafka}",
                f"brinnatt/strimzi-drain-cleaner:{self.v_strimzi_drain_cleaner}",
            ],
            "mongodb": [
                f"brinnatt/percona-server-mongodb-operator:{self.v_mongodb_operator}",
                f"brinnatt/percona-server-mongodb:{self.v_mongodb}",
                f"brinnatt/percona-backup-mongodb:{self.v_mongodb_backup}",
                f"brinnatt/percona-fluentbit:{self.v_mongodb_fluentbit}",
                f"brinnatt/mongodb-exporter:{self.v_mongodb_exporter}",
            ],
            "redis": [
                f"brinnatt/redis-operator:{self.v_redis_operator_image}",
                f"brinnatt/redis:{self.v_redis}",
                f"brinnatt/redis:{self.v_redis_cluster_image}",
                f"brinnatt/redis-exporter:{self.v_redis_exporter}",
            ],
        }
