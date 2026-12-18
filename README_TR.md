# Keenetic Router - Home Assistant Entegrasyonu

[English](README.md)

Keenetic routerlar için Home Assistant özel entegrasyonu: sistem bilgisi, Wi-Fi ağları, ethernet portları, mesh düğümleri, mobil (LTE) arayüz ve router'ı yeniden başlatma.

[akinin/ha_keenetic](https://github.com/akinin/ha_keenetic) (MIT lisansı) projesinin KeeneticOS 5.x için güncellenmiş hâlidir.

## Kurulum (HACS)

1. HACS -> sağ üst üç nokta -> **Custom repositories (Özel depolar)**
2. Depo: `https://github.com/karaagacmehmet/ha_keenetic`, kategori: **Integration**
3. **Keenetic Router**'ı kurup Home Assistant'ı yeniden başlatın
4. Bu depoda yeni bir sürüm (release) yayınlandığında HACS güncelleme bildirimi gösterir

El ile kurulum: `custom_components/ha_keenetic` klasörünü `config/custom_components/` içine kopyalayıp yeniden başlatın.

## Ayarlar

*Ayarlar -> Cihazlar ve hizmetler -> Entegrasyon ekle -> Keenetic Router*

- **Host:** router'ın **IPv4** adresi (örn. `192.168.1.1`)
- **Port:** `80` (router web arayüzü)
- **Kullanıcı/şifre:** `admin` ya da ayrı bir router kullanıcısı. Ayrı kullanıcıda **Web interface** yetkisi yeterlidir.

KeeneticOS 5.x'te oluşturulan kullanıcılar yalnızca NDW4 yöntemiyle giriş yapabilir; bu sürüm bunu destekler. Eski port yönlendirme (`81 -> 79`) artık gerekli değil.

## Varlıklar

- **Sensörler:** sistem, Wi-Fi, ethernet, mesh, mobil
- **Anahtarlar:** her Wi-Fi ağı ve bandı için bir anahtar (örn. *Guest 2.4GHz*, *Guest 5GHz*), router arayüzüyle aynı şekilde çalışır; mobil arayüz
- **Düğme:** Reboot router

## Notlar

- Wi-Fi anahtarları arayüzdeki "2.4/5" kutuları gibi çalışır ve yapılandırmayı **kaydeder**. Çok sık çalışan otomasyonlarda kullanmayın.
- Bir ağın son açık bandı HA'dan kapatılamaz; router'daki *Active* anahtarını kullanın.
- Her anahtar/yeniden başlatma komutu günlüğe bir satır yazar (`Keenetic ... -> HTTP 200 ... read back: ...`). Sorun bildirirken bu satırı ekleyin.
- Giriş sorunu için `tools/keenetic_login_test.py` (Python 3, `pip install cryptography`) giriş akışını ve entegrasyonun kullandığı uçları bilgisayarınızdan dener.

## Lisans

MIT, bkz. [LICENSE](LICENSE). Özgün çalışma: Anton Akinin.
