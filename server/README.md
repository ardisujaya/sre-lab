# Set up the public server

This turns a new Ubuntu 24.04 LTS server, from any provider, into a locked-down, one-node Kubernetes cluster.

**What protects it**

| Risk | Protection |
|---|---|
| Guessing the password | SSH accepts keys only, and never `root` |
| Open ports | The firewall opens SSH only, and only to one address if you set it. The website opens no port: Cloudflare Tunnel connects from the inside out |
| Known security holes | Security updates install every day, with a restart at 3 AM Jakarta time when needed |
| Reaching the admin tools | Prometheus, Alertmanager, Argo CD and the Kubernetes API have no public address |
| Changing the dashboard | Grafana is view-only, and nobody can log in |
| Misusing the network tools | Private addresses are refused in the code and again by the network. Every visitor has a rate limit |

**What has been tested:** the SSH, firewall and update steps, on an Ubuntu 24.04 container. Installing Kubernetes and connecting the tunnel need a real server, so check those carefully the first time.

## 1. Prepare the server

Rent it with Ubuntu 24.04 LTS, and add your SSH key while ordering if the provider offers that. If it only gives you a password, copy your key over first:

```bash
ssh-keygen -t ed25519 -f ~/.ssh/sre-lab-server
ssh-copy-id -i ~/.ssh/sre-lab-server.pub -p PORT root@SERVER
```

Many cheap servers share one address, and SSH has its own port number there. Use that number for `PORT`, and for `ansible_port` in the inventory.

The playbook creates the user `ardi`, lets it in with that key, and then turns off passwords and `root` logins.

```bash
brew install ansible
cd server
cp inventory.example.ini inventory.ini   # then fill in the server's address
ansible-playbook -i inventory.ini playbook.yml
```

Keep your old SSH session open until `ssh -i ~/.ssh/sre-lab-server -p PORT ardi@SERVER` works in a second one. Then change `ansible_user` to `ardi` in `inventory.ini`.

### If your home address changes

With `ssh_from` set, SSH stops answering when your internet provider gives you a new address. To get back in:

1. Open the server's web console in your provider's panel and log in as `root` with the server's password. This isn't SSH, so the firewall doesn't block it.
2. Look up your new address with `curl -4 https://ifconfig.me` on your own computer, then run this in the console:
   ```bash
   ufw limit from NEW_ADDRESS to any port 22 proto tcp
   ```
3. Change `ssh_from` in `inventory.ini` too, and remove the old rule with `ufw status numbered` and `ufw delete NUMBER`.

## 2. Use the cluster from your Mac

The Kubernetes API isn't public, so reach it through SSH. Keep this running:

```bash
ssh -N -i ~/.ssh/sre-lab-server -p PORT -L 16443:127.0.0.1:6443 ardi@SERVER
```

In another terminal, copy the access file. It gives full control of the cluster, so keep it private:

```bash
ssh -i ~/.ssh/sre-lab-server -p PORT ardi@SERVER sudo cat /etc/rancher/k3s/k3s.yaml | sed 's/:6443/:16443/' > ~/.kube/sre-lab-server
chmod 600 ~/.kube/sre-lab-server
export KUBECONFIG=~/.kube/sre-lab-server
```

## 3. Connect Cloudflare

On your computer, sign in and choose `ardisujaya.id` in the browser. This saves a certificate that can change the domain's DNS, so keep `~/.cloudflared` private.

```bash
brew install cloudflared
cloudflared tunnel login
```

Create the tunnel and point both addresses to it. [`k8s/server/tunnel.yml`](../k8s/server/tunnel.yml) says where each address goes.

```bash
cloudflared tunnel create sre-lab
cloudflared tunnel route dns sre-lab check.ardisujaya.id
cloudflared tunnel route dns sre-lab status.ardisujaya.id
```

Save the tunnel's token in the cluster. It never goes into Git, and this way it is never shown either:

```bash
kubectl create namespace tunnel
cloudflared tunnel token sre-lab | tr -d '\n' | kubectl -n tunnel create secret generic tunnel-token --from-file=token=/dev/stdin
```

## 4. Deploy

Follow [`k8s/README.md`](../k8s/README.md) from "Install Argo CD", then turn on the tunnel:

```bash
kubectl apply -f ../k8s/argocd/server.yaml
```

## 5. Send alerts to Telegram

Make a bot with [@BotFather](https://t.me/BotFather), open its chat, and press Start. Then run this on your computer. It asks for the bot's token without showing it, saves it in the cluster, and sends you a test message:

```bash
./telegram.sh
```

## 6. Check it from outside

- https://check.ardisujaya.id opens the site, and https://status.ardisujaya.id opens the dashboard.
- From your own address, only SSH answers on the server. From any other address, nothing does. If the provider shares one address between customers, other open ports can be theirs.
- 40 quick requests to `/api/check` from one address get some `429` answers, while another connection still works.
