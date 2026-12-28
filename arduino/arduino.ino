#include <SoftwareSerial.h>
#include <DFRobotDFPlayerMini.h>  
#include "iarduino_RTC.h"



#define led0 2 //green
#define led1 3 //blue
#define led2 4 //red
#define bl 10 //bok
#define ble 11 
#define module 5 //motion
#define butt 8 //alarm
#define micro 5 //alarm
#define photo 0 //light
#define clck 35
#define dat 37
#define rst 39
#define wemosrx 42
#define wemostx 40

#define dyn 13 // When mp3 is broken

SoftwareSerial myMP(52, 53);
SoftwareSerial wemos(wemosrx, wemostx);
DFRobotDFPlayerMini myMP3; 
iarduino_RTC rtc(RTC_DS1302,rst, clck, dat);


bool flag = 0;
bool time = 1;
bool mic = 1;
float volt = 0;
int value, modval, value1;

void setup() {
  Serial.begin(9600);
  pinMode(led0, OUTPUT);
  pinMode(led1, OUTPUT);
  pinMode(led2, OUTPUT);
  pinMode(bl, OUTPUT);
  pinMode(ble, OUTPUT);
  pinMode(butt, INPUT_PULLUP);
  pinMode(module, INPUT);
  myMP.begin(9600);
  wemos.begin(9600); 
  myMP3.begin(myMP); 
  myMP3.volume(30);
  rtc.begin();

  digitalWrite(led0, HIGH);
  digitalWrite(led1, HIGH);
  digitalWrite(led2, HIGH);
  digitalWrite(bl, HIGH);
  digitalWrite(ble, HIGH);
  delay(1000);
  digitalWrite(led0, LOW);
  digitalWrite(led1, LOW);
  digitalWrite(led2, LOW);
  digitalWrite(bl, LOW);
  digitalWrite(ble, LOW);
}

char timeget(){
  return rtc.gettime("H");
}
void lights(){
  modval = digitalRead(module);
  value = analogRead(photo);
  char h = timeget();
  int hrs = h - '0';
  if ((value < 40 && modval) || (time && ((hrs > 19 || hrs < 7) ))) {
    for (int x = 0; x < 15000; x++){
      value = analogRead(photo);
      h = timeget();
      hrs = h - '0';
      if ((time && (hrs < 19 || hrs > 7)) &&  (value > 40)){
        digitalWrite(led0, LOW);
        digitalWrite(led1, LOW);
        digitalWrite(led2, LOW);
        digitalWrite(bl, LOW);
        digitalWrite(ble, LOW);
        break;
      }else if ((value < 40 && !modval) || (value > 40)){
        digitalWrite(led0, LOW);
        digitalWrite(led1, LOW);
        digitalWrite(led2, LOW);
        digitalWrite(bl, LOW);
        digitalWrite(ble, LOW);
        break;
      }
      digitalWrite(led0, HIGH);
      digitalWrite(led1, HIGH);
      digitalWrite(led2, HIGH);
      digitalWrite(bl, HIGH);
      digitalWrite(ble, HIGH);
      alarm();
      delay(100);
    }
  } else if ((value < 40 && !modval)||(value > 40)||(time && (hrs < 19 || hrs > 7))){
        digitalWrite(led0, LOW);
        digitalWrite(led1, LOW);
        digitalWrite(led2, LOW);
        digitalWrite(ble, LOW);
        digitalWrite(bl, LOW);
  }
  alarm();
}

void alarmeter(){
      digitalWrite(led0, LOW);
      digitalWrite(led1, LOW);
      digitalWrite(led2, LOW);
      digitalWrite(bl, LOW);
      digitalWrite(ble, LOW);
      //myMP3.play(2);
      delay(3000);
      //myMP3.play(1);
      for (int x = 0; x < 20; x++){
        tone(dyn, 1000);
        digitalWrite(led2, LOW);
        digitalWrite(led1, HIGH);
        digitalWrite(bl, HIGH);
        digitalWrite(ble, LOW);
        delay(270);
        digitalWrite(led1, LOW);
        digitalWrite(led2, HIGH);
        digitalWrite(bl, LOW);
        digitalWrite(ble, HIGH);
        tone(dyn, 2000);
        delay(270);
      }
      //myMP3.stop();
      noTone(dyn);
}

void alarm() {
  value1  = !digitalRead(butt);
  volt = (float)(analogRead(micro) * 5.0) / 1024;
  Serial.println(volt);
  if ((value1 == 1 && flag == 0) || (volt > 2.4 && mic)){
    flag = 1;
  }else if ((value1 == 1 && flag == 1)||(volt <  2.4 && mic)){
    flag = 0;
  }
  if ((flag == 1 &&   value1 == 1) || (mic && volt > 2.4)){
    alarmeter();
  }
}



void etlights(){
  char wms = wemos.read();
  while (wms != 't'){
      digitalWrite(led0, HIGH);
      digitalWrite(led1, HIGH);
      digitalWrite(led2, HIGH);
      digitalWrite(bl, HIGH);
      digitalWrite(ble, HIGH);
      alarm();
      delay(100);
      char wms = wemos.read();
      char srl = Serial.read();
      if (wms == 't' or srl == 't'){// light no
          break;
      }else if (wms == 'o' or srl == 'o'){//light yes
          etlights();
      }else if (wms == 'a' or srl == 'a'){//alarm
          alarmeter();
      }else if (wms == 'v' or srl == 'v'){//microon
        mic = true;
      }else if (wms == 'w'  or srl == 'w'){//microoff
        mic = true;
      }else if (wms == 'r' or srl == 'r'){//rtc
        time = false;
      }else if (wms == 'e' or srl == 'e'){//rtc
        time = true;
      }
      wms = ' '; srl = ' ';
  }
  digitalWrite(led0, LOW);
  digitalWrite(led1, LOW);
  digitalWrite(led2, LOW);
  digitalWrite(bl, LOW);
  digitalWrite(ble, LOW);
}

void loop() {
  lights();
  char wms = wemos.read();
  char srl = Serial.read();
  Serial.println(wms);
  Serial.write(wms);
  wemos.println(srl);
  wemos.write(srl);
  if (wms == 't' or srl == 't'){// light no
    lights();
  }else if (wms == 'o' or srl == 'o'){//light yes
    etlights();
  }else if (wms == 'a' or srl == 'a'){//alarm
    alarmeter();
  }else if (wms == 'v' or srl == 'v'){//microon
    mic = true;
  }else if (wms == 'w' or srl == 'w'){//microoff
    mic = false;
  }else if (wms == 'r' or srl == 'r'){//rtc
    time = false;
  }else if (wms == 'e' or srl == 'e'){//rtc
    time = true;
  }
  wms = ' '; srl = ' ';
}