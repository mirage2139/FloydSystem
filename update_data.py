import time
print("Project Floyd bus stations")
def recurse():
    a = input("Would you like to update data of this bus station? Y/N\n")
    if a == "Y" or a == "1" or a == "y":
        a = input("Are you sure? Y/N\n")
        if a == "Y" or a == "1" or a == "y":
            bus_name = str(input("Please enter title of the station: "))
            bus_url = str(input("Please enter URL (YandexMaps) of the station: "))
            try:
                with open("info\data.txt", "w", encoding="utf-8") as f:
                    f.write(f"{bus_name}\n{bus_url}")
                    f.close
            except Exception as e:
                print("An error occured, please, check the software")
                print(e)
                time.sleep(3)
                exit()
            print(f"Data of the {bus_name} has been successfuly saved!")
            time.sleep(3)
            exit()
        elif a == "N" or a == "2" or a == "n":
            exit()
        else:
            print("Invalid input, please retry\n")
            recurse()
    elif a == "N" or a == "2" or a == "n":
        exit()
    else:
        print("Invalid input, please retry\n")
        recurse()
recurse()
