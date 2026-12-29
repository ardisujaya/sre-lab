# Set up the public server

This turns a new Ubuntu server into a locked-down, one-node Kubernetes cluster.

**What protects it**

| Risk | Protection |
|---|---|
| Guessing the password | SSH accepts keys only, and never `root` |
| Open ports | The firewall opens SSH only. The website opens no port: Cloudflare Tunnel connects from the inside out |
| Known security holes | Security updates install every day, with a restart at 3 AM Jakarta time when needed |
| Reaching the admin tools | Prometheus, Alertmanager, Argo CD and the Kubernetes API have no public address |
| Changing the dashboard | Grafana is view-only, and nobody can log in |
| Misusing the network tools | Private addresses are refused in the code and again by the network. Every visitor has a rate limit |

**What has been tested:** the SSH, firewall and update steps, on an Ubuntu 26.04 container. Installing Kubernetes and connecting the tunnel need a real server, so check those carefully the first time.

## 1. Prepare the server

Your SSH key must already be on the server. The playbook stops if it isn't, so that it can't lock you out.

```bash
brew install ansible
cd server
cp inventory.example.ini inventory.ini   # then fill in the server's address
ansible-playbook -i inventory.ini playbook.yml
```

Before you close your SSH session, open a second one to check that you can still get in.

## 2. Use the cluster from your Mac

The Kubernetes API isn't public, so reach it through SSH. Keep this running:

```bash
ssh -N -L 16443:127.0.0.1:6443 ubuntu@SERVER
```

In another terminal, copy the access file. It gives full control of the cluster, so keep it private:

```bash
ssh ubuntu@SERVER sudo cat /etc/rancher/k3s/k3s.yaml | sed 's/:6443/:16443/' > ~/.kube/sre-lab-server
chmod 600 ~/.kube/sre-lab-server
export KUBECONFIG=~/.kube/sre-lab-server
```

## 3. Connect Cloudflare

1. In Cloudflare's Zero Trust dashboard, create a tunnel named `sre-lab` and copy its token.
2. Add two public hostnames to it, `check.ardisujaya.id` and `status.ardisujaya.id`. Point both to `http://traefik.kube-system.svc.cluster.local:80`.
3. Save the token in the cluster. It never goes into Git, and this way it stays out of your shell history too:
   ```bash
   kubectl create namespace tunnel
   read -rs TOKEN && printf %s "$TOKEN" | kubectl -n tunnel create secret generic tunnel-token --from-file=token=/dev/stdin; unset TOKEN
   ```

## 4. Deploy

Follow [`k8s/README.md`](../k8s/README.md) from "Install Argo CD", then turn on the tunnel:

```bash
kubectl apply -f ../k8s/argocd/server.yaml
```

## 5. Check it from outside

- https://check.ardisujaya.id opens the site, and https://status.ardisujaya.id opens the dashboard.
- `nmap -Pn SERVER` shows only port 22.
- 40 quick requests to `/api/check` from one address get some `429` answers, while another connection still works.
