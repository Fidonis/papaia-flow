# One throw-away image for the egress proxy, the probes and the local
# stand-in servers of spike (g). Never shipped.
FROM python:3.12-alpine

# Stand-in servers and clients for the raw protocols: OpenSSH (BSD), Mosquitto
# (EPL-2.0/EDL-1.0), Samba (GPL-3.0, test-only network service), iproute2 and
# bind-tools for the probes.
SHELL ["/bin/ash", "-eo", "pipefail", "-c"]
# hadolint ignore=DL3018
RUN apk add --no-cache openssh-server openssh-client openssh-sftp-server mosquitto \
        samba-server samba-common-tools iproute2 bind-tools \
    && adduser -D -s /bin/sh tester \
    && echo "tester:spike-only-password" | chpasswd \
    && printf 'spike-only-password\nspike-only-password\n' | smbpasswd -a -s tester \
    && mkdir -p /srv/share /etc/ssh/authorized_keys /opt/spike/keys /run \
    && echo "stand-in file" > /srv/share/readme.txt \
    && ssh-keygen -A \
    && ssh-keygen -q -t ed25519 -N "" -f /opt/spike/keys/id_ed25519 \
    && cp /opt/spike/keys/id_ed25519.pub /etc/ssh/authorized_keys/tester \
    && chmod 600 /opt/spike/keys/id_ed25519 && chmod 644 /etc/ssh/authorized_keys/tester

COPY conf/smb.conf /etc/samba/smb.conf
COPY conf/mosquitto.conf /etc/mosquitto/spike.conf
COPY conf/sshd_config /etc/ssh/sshd_config

COPY image/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --no-deps -r /tmp/requirements.txt

COPY src/ /opt/spike/
COPY manifests/ /opt/spike/manifests/
WORKDIR /opt/spike
