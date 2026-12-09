```
python3 -m benchmarks.stage36_diagnostic --env-file .env
```

# Vòng 1 & Vòng 2

| Days per game | Loại map | Kích thước | Agents | Seconds/day | File .env |
| --- | --- | --- | --- | --- | --- |
| 6 | Easy | 32×32 | 7 | 30s | `.env_ase_light` |
| 7 | Medium | 20×20 | 4 | 45s | `.env_recovery_b0` |
| 8 | Hard | 26×26 | 5 | 45s | `.env_ase_balanced` |
| 10 | Very Hard | 32×32 | 5 | 45s | `.env_ase_light` |

## Easy
```
sh run.sh run-api --env-file .env_ase_light --submit --confirm-active
```

## Medium
```
sh run.sh run-api --env-file .env_recovery_b0 --submit --confirm-active
```

## Hard
```
sh run.sh run-api --env-file .env_ase_balanced --submit --confirm-active
```

# Very Hard
```
sh run.sh run-api --env-file .env_ase_light --submit --confirm-active
```

# Vòng 3

| Days per game | Loại map | Kích thước | Agents | Seconds/day | File .env |
| --- | --- | --- | --- | --- | --- |
| 7 | Medium | 24×24 | 5 | 60s | `.env_ase_b0` |
| 8 | Hard | 32×32 | 7 | 60s | `.env_recovery_light` |

## Medium
```
sh run.sh run-api --env-file .env_ase_b0 --submit --confirm-active
```

## Hard
```
sh run.sh run-api --env-file .env_recovery_light --submit --confirm-active
```


# Bảng tổng hợp
| Vòng | Map | Policy | Seconds | Trials | Lookahead | ALNS iterations | Workers |
| --- | --- | --- | --- | --- | --- | --- | --- |
| V1–V2 | Easy | ASE | 15 | 18 | 3 | 8000 | 4 |
| V1–V2 | Medium | Recovery | 5 | 6 | 2 | 400 | 4 |
| V1–V2 | Hard | ASE | 60 | 45 | 4 | 15000 | 8 |
| V1–V2 | Very Hard | ASE | 15 | 18 | 3 | 8000 | 4 |
| V3 | Medium | ASE | 5 | 6 | 2 | 400 | 4 |
| V3 | Hard | Recovery | 15 | 18 | 3 | 8000 | 4 |

# Cài chứng chỉ

```
curl -fL -o procon26-ca.crt https://hexudon.hairbui76.id.vn/procon26-ca.crt

sudo cp procon26-ca.crt /etc/pki/ca-trust/source/anchors/

sudo update-ca-trust extract
```

Nếu trình duyệt vẫn cảnh báo, cài thêm chứng chỉ vào NSS database:
```
sudo dnf install nss-tools

mkdir -p "$HOME/.pki/nssdb"

certutil -d "sql:$HOME/.pki/nssdb" \
    -A -t "C,," \
    -n procon26 \
    -i procon26-ca.crt
```
