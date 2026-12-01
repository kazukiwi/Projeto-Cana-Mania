/*
 * Cana Mania - RFID de saldo ficticio controlado pelo banco do sistema.
 * O UID identifica o cartao; nenhum saldo/dado e gravado no chip.
 * LCD I2C: GND/GND, VCC/5V, SDA/A4, SCL/A5.
 * RC522: SS/D10, SCK/D13, MOSI/D11, MISO/D12, RST/D9, VCC/3.3V, GND comum.
 * Use conversao de nivel 5V->3.3V nos sinais do Uno para o RC522.
 */
#include <Wire.h>
#include <SPI.h>
#include <MFRC522.h>
#include <LiquidCrystal_I2C.h>
#include <avr/pgmspace.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

const byte RFID_SS = 10;
const byte RFID_RST = 9;
const unsigned long TIMEOUT_TAG = 120000UL;
const unsigned long TIMEOUT_CADASTRO = 180000UL;
const unsigned long TIMEOUT_PAGAMENTO = 15000UL;
const unsigned long TEMPO_RESULTADO = 5000UL;
MFRC522 rfid(RFID_SS, RFID_RST);
LiquidCrystal_I2C lcd(0x27, 16, 2);

enum Estado { OCIOSO, EXIBINDO_RESULTADO, ESPERANDO_TAG_IDENTIFICAR, ESPERANDO_TAG_PAGAR, ESPERANDO_CONFIRMACAO, ESPERANDO_RESPOSTA_PAGAMENTO };
Estado estado = OCIOSO;
unsigned long iniciadoEm = 0;
char linhaSerial[64];
byte indiceSerial = 0;
unsigned long valorPendente = 0;
char codigoPedido[7] = "";
bool exibindoCodigo = false;
unsigned long ultimaTroca = 0;
unsigned long resultadoIniciadoEm = 0;
char comandoPendente[64] = "";

const byte LCD_COLUNAS = 16;
const byte LCD_CARACTERES = 8;
const unsigned long TEMPO_PAGINA_LCD = 1100UL;
const char simbolosLCD[] PROGMEM = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ$,:/-?";
const byte fonteLCD[][7] PROGMEM = {
  {14,17,19,21,25,17,14}, {4,12,4,4,4,4,14},
  {14,17,1,2,4,8,31}, {30,1,1,14,1,1,30},
  {2,6,10,18,31,2,2}, {31,16,16,30,1,1,30},
  {14,16,16,30,17,17,14}, {31,1,2,4,8,8,8},
  {14,17,17,14,17,17,14}, {14,17,17,15,1,1,14},
  {14,17,17,31,17,17,17}, {30,17,17,30,17,17,30},
  {14,17,16,16,16,17,14}, {30,17,17,17,17,17,30},
  {31,16,16,30,16,16,31}, {31,16,16,30,16,16,16},
  {14,17,16,23,17,17,15}, {17,17,17,31,17,17,17},
  {14,4,4,4,4,4,14}, {7,2,2,2,2,18,12},
  {17,18,20,24,20,18,17}, {16,16,16,16,16,16,31},
  {17,27,21,21,17,17,17}, {17,25,21,19,17,17,17},
  {14,17,17,17,17,17,14}, {30,17,17,30,16,16,16},
  {14,17,17,17,21,18,13}, {30,17,17,30,20,18,17},
  {15,16,16,14,1,1,30}, {31,4,4,4,4,4,4},
  {17,17,17,17,17,17,14}, {17,17,17,17,17,10,4},
  {17,17,17,21,21,21,10}, {17,17,10,4,10,17,17},
  {17,17,10,4,4,4,4}, {31,1,2,4,8,16,31},
  {4,15,20,14,5,30,4}, {0,0,0,0,0,4,8},
  {0,0,4,0,4,0,0}, {1,1,2,4,8,16,16},
  {0,0,0,14,0,0,0}, {14,17,1,2,4,0,4}
};
char telaLCD[2 * LCD_COLUNAS];
byte primeiraLinhaLCD = 0;
bool telaPaginada = false;
unsigned long ultimaPaginaLCD = 0;

void criarCaractereInvertido(byte posicao, char caractere) {
  const char *simbolo = strchr_P(simbolosLCD, caractere);
  byte indice = simbolo ? simbolo - simbolosLCD : sizeof(simbolosLCD) - 2;
  byte pixels[8] = {};
  // A oitava linha do LCD fica vazia na fonte normal.
  for (byte linha = 0; linha < 7; ++linha) {
    byte original = pgm_read_byte(&fonteLCD[indice][linha]);
    for (byte coluna = 0; coluna < 5; ++coluna) {
      pixels[7 - linha] |= ((original >> coluna) & 1) << (4 - coluna);
    }
  }
  lcd.createChar(posicao, pixels);
}

byte caractereNativoInvertido(char caractere) {
  if (caractere == ',') return (byte)39;  // A apostrofe girada aproxima a virgula.
  if (strchr(" HINOSXZ08-", caractere)) return (byte)caractere;
  return 0;
}

byte coletarCaracteresLCD(byte inicio, byte fim, char *caracteres) {
  byte quantidade = 0;
  for (byte i = inicio; i < fim; ++i) {
    char caractere = telaLCD[i];
    if (caractereNativoInvertido(caractere) || memchr(caracteres, caractere, quantidade)) continue;
    if (quantidade == LCD_CARACTERES) return LCD_CARACTERES + 1;
    caracteres[quantidade++] = caractere;
  }
  return quantidade;
}

void desenharPaginaLCD() {
  char caracteres[LCD_CARACTERES];
  byte inicio = telaPaginada ? primeiraLinhaLCD * LCD_COLUNAS : 0;
  byte fim = telaPaginada ? inicio + LCD_COLUNAS : sizeof(telaLCD);
  byte quantidade = coletarCaracteresLCD(inicio, fim, caracteres);

  lcd.clear();
  for (byte i = 0; i < quantidade && i < LCD_CARACTERES; ++i) {
    criarCaractereInvertido(i, caracteres[i]);
  }
  for (byte i = inicio; i < fim; ++i) {
    char caractere = telaLCD[i];
    if (caractere == ' ') continue;
    byte glifo = caractereNativoInvertido(caractere);
    if (!glifo) {
      const char *posicao = (const char *)memchr(caracteres, caractere, min(quantidade, LCD_CARACTERES));
      glifo = posicao ? (byte)(posicao - caracteres) : (byte)caractere;
    }
    lcd.setCursor(LCD_COLUNAS - 1 - i % LCD_COLUNAS, 1 - i / LCD_COLUNAS);
    lcd.write(glifo);
  }
  if (telaPaginada) primeiraLinhaLCD = 1 - primeiraLinhaLCD;
  ultimaPaginaLCD = millis();
}
void mostrar(const char *linha1, const char *linha2) {
  memset(telaLCD, ' ', sizeof(telaLCD));
  const char *linhas[] = {linha1, linha2};
  for (byte linha = 0; linha < 2; ++linha) {
    for (byte coluna = 0; coluna < LCD_COLUNAS && linhas[linha][coluna]; ++coluna) {
      char caractere = linhas[linha][coluna];
      telaLCD[linha * LCD_COLUNAS + coluna] =
          caractere >= 'a' && caractere <= 'z' ? caractere - 'a' + 'A' : caractere;
    }
  }
  char caracteres[LCD_CARACTERES];
  primeiraLinhaLCD = 0;
  telaPaginada = coletarCaracteresLCD(0, sizeof(telaLCD), caracteres) > LCD_CARACTERES;
  desenharPaginaLCD();
}

void formatarValor(char *texto, unsigned long centavos) {
  snprintf(texto, LCD_COLUNAS + 1, "%lu,%02lu", centavos / 100, centavos % 100);
}

void iniciarBoasVindas() {
  estado = OCIOSO;
  mostrar("Bem vindo", "Cana Mania");
}

void exibirResultado() {
  estado = EXIBINDO_RESULTADO;
  resultadoIniciadoEm = millis();
}

void telaAguardarTag(bool pagamento) {
  if (pagamento) mostrar("Compra teste", "Leia o cartao");
  else mostrar("Cadastro / saldo", "Leia a tag");
}

void telaPagamento(unsigned long centavos) {
  char valor[LCD_COLUNAS + 1];
  char pedido[LCD_COLUNAS + 1];
  formatarValor(valor, centavos);
  if (exibindoCodigo && codigoPedido[0]) {
    snprintf(pedido, sizeof(pedido), "N: %s", codigoPedido);
    mostrar(valor, pedido);
  } else {
    mostrar(valor, "Leia o cartao");
  }
}

bool obterCentavos(const char *texto, unsigned long &valor) {
  if (!texto || !*texto) return false;
  for (const char *p = texto; *p; ++p) if (*p < '0' || *p > '9') return false;
  char *fim = NULL;
  valor = strtoul(texto, &fim, 10);
  return fim && *fim == '\0' && valor <= 2147483647UL;
}

void mostrarSaldo(const char *titulo, unsigned long centavos) {
  char valor[LCD_COLUNAS + 1];
  formatarValor(valor, centavos);
  mostrar(titulo, valor);
}

void mostrarUID() {
  Serial.print("TAG|");
  for (byte i = 0; i < rfid.uid.size; i++) {
    if (rfid.uid.uidByte[i] < 0x10) Serial.print('0');
    Serial.print(rfid.uid.uidByte[i], HEX);
  }
  Serial.println();
}

void cancelar(const char *mensagem) {
  comandoPendente[0] = '\0';
  mostrar(mensagem, "Tente de novo");
  exibirResultado();
  Serial.println("RESULT|CANCELADO");
}

void processar(const char *linha) {
  if (strcmp(linha, "PING") == 0) { Serial.println("PONG"); return; }
  if (strcmp(linha, "CANCELAR") == 0) {
    if (estado == EXIBINDO_RESULTADO && comandoPendente[0]) {
      comandoPendente[0] = '\0'; Serial.println("RESULT|CANCELADO"); return;
    }
    cancelar("Cancelado"); return;
  }

  // A próxima venda pode chegar imediatamente da fila; não interromper a mensagem atual.
  if (estado == EXIBINDO_RESULTADO && (strcmp(linha, "IDENTIFICAR") == 0 || strncmp(linha, "PAGAR|", 6) == 0)) {
    strncpy(comandoPendente, linha, sizeof(comandoPendente) - 1);
    comandoPendente[sizeof(comandoPendente) - 1] = '\0';
    return;
  }

  if (strcmp(linha, "IDENTIFICAR") == 0) {
    estado = ESPERANDO_TAG_IDENTIFICAR; iniciadoEm = millis();
    telaAguardarTag(false); Serial.println("AGUARDANDO|IDENTIFICAR"); return;
  }
  if (strncmp(linha, "PAGAR|", 6) == 0) {
    unsigned long cents;
    char valorTexto[16];
    const char *separador = strchr(linha + 6, '|');
    size_t tamanho = separador ? (size_t)(separador - (linha + 6)) : strlen(linha + 6);
    if (tamanho == 0 || tamanho >= sizeof(valorTexto)) { Serial.println("ERRO|VALOR"); return; }
    memcpy(valorTexto, linha + 6, tamanho); valorTexto[tamanho] = '\0';
    if (!obterCentavos(valorTexto, cents)) { Serial.println("ERRO|VALOR"); return; }
    codigoPedido[0] = '\0';
    if (separador) { strncpy(codigoPedido, separador + 1, 6); codigoPedido[6] = '\0'; }
    valorPendente = cents; exibindoCodigo = false; ultimaTroca = millis();
    estado = ESPERANDO_TAG_PAGAR; iniciadoEm = millis();
    telaPagamento(cents); Serial.println("AGUARDANDO|PAGAR"); return;
  }

  unsigned long saldo;
  if (strncmp(linha, "CADASTRO_OK|", 12) == 0 && obterCentavos(linha + 12, saldo)) {
    mostrarSaldo("Cartao criado", saldo); exibirResultado(); Serial.println("RESULT|CADASTRO_OK"); return;
  }
  if (strncmp(linha, "RECARGA_OK|", 11) == 0 && obterCentavos(linha + 11, saldo)) {
    mostrarSaldo("Recarga feita", saldo); exibirResultado(); Serial.println("RESULT|RECARGA_OK"); return;
  }
  if (strncmp(linha, "SALDO|", 6) == 0 && obterCentavos(linha + 6, saldo)) {
    mostrarSaldo("Saldo disponivel", saldo); exibirResultado(); Serial.println("RESULT|SALDO"); return;
  }
  if (strncmp(linha, "APROVADO|", 9) == 0 && obterCentavos(linha + 9, saldo)) {
    mostrar("Compra aprovada", ""); exibirResultado(); Serial.println("RESULT|APROVADO"); return;
  }
  if (strncmp(linha, "BRINDE|", 7) == 0 && obterCentavos(linha + 7, saldo)) {
    mostrar("Compra aprovada", ""); exibirResultado(); Serial.println("RESULT|BRINDE"); return;
  }
  if (strncmp(linha, "NEGADO|SALDO_INSUFICIENTE|", 26) == 0 && obterCentavos(linha + 26, saldo)) {
    mostrarSaldo("Saldo insuf", saldo); exibirResultado(); Serial.println("RESULT|NEGADO|SALDO_INSUFICIENTE"); return;
  }
  if (strcmp(linha, "NEGADO|NAO_CADASTRADO") == 0) {
    mostrar("Cartao nao", "cadastrado"); exibirResultado(); Serial.println("RESULT|NEGADO|NAO_CADASTRADO"); return;
  }
  if (strncmp(linha, "NEGADO|", 7) == 0) {
    mostrar("Compra negada", ""); exibirResultado(); Serial.println("RESULT|NEGADO"); return;
  }
  Serial.println("ERRO|COMANDO");
}

void setup() {
  Serial.begin(9600); Wire.begin(); lcd.init(); lcd.backlight();
  SPI.begin(); rfid.PCD_Init();
  iniciarBoasVindas();
  delay(80); Serial.println("READY");
}

void loop() {
  if (telaPaginada && millis() - ultimaPaginaLCD >= TEMPO_PAGINA_LCD) desenharPaginaLCD();

  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\r') continue;
    if (c == '\n') { linhaSerial[indiceSerial] = '\0'; processar(linhaSerial); indiceSerial = 0; }
    else if (indiceSerial < sizeof(linhaSerial) - 1) linhaSerial[indiceSerial++] = c;
    else { indiceSerial = 0; Serial.println("ERRO|LINHA_LONGA"); }
  }

  if (estado == OCIOSO) return;
  if (estado == EXIBINDO_RESULTADO) {
    if (millis() - resultadoIniciadoEm >= TEMPO_RESULTADO) {
      iniciarBoasVindas();
      if (comandoPendente[0]) {
        char proximoComando[sizeof(comandoPendente)];
        strcpy(proximoComando, comandoPendente);
        comandoPendente[0] = '\0';
        processar(proximoComando);
      }
    }
    return;
  }
  if (estado == ESPERANDO_TAG_PAGAR && codigoPedido[0] && millis() - ultimaTroca >= 2500UL) {
    exibindoCodigo = !exibindoCodigo; ultimaTroca = millis(); telaPagamento(valorPendente);
  }
  unsigned long limite = (estado == ESPERANDO_TAG_IDENTIFICAR || estado == ESPERANDO_TAG_PAGAR) ? TIMEOUT_TAG :
                         (estado == ESPERANDO_CONFIRMACAO ? TIMEOUT_CADASTRO : TIMEOUT_PAGAMENTO);
  if (millis() - iniciadoEm >= limite) {
    mostrar("Tempo esgotado", ""); exibirResultado(); Serial.println("EXPIRADO"); return;
  }

  if ((estado == ESPERANDO_TAG_IDENTIFICAR || estado == ESPERANDO_TAG_PAGAR) &&
      rfid.PICC_IsNewCardPresent() && rfid.PICC_ReadCardSerial()) {
    bool pagar = estado == ESPERANDO_TAG_PAGAR;
    mostrarUID(); rfid.PICC_HaltA(); rfid.PCD_StopCrypto1();
    iniciadoEm = millis();
    estado = pagar ? ESPERANDO_RESPOSTA_PAGAMENTO : ESPERANDO_CONFIRMACAO;
    mostrar("Cartao lido", "Espere");
  }
}
