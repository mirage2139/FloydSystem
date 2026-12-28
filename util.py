from moviepy.editor import *
import numpy
import cv2
import glob
from PIL import Image
'''
def convert(gif):
    images = glob.glob(f"temp_files//frames//*.jpg")
    images.sort()
    frames = [Image.open(image) for image in images]
    frame_one = frames[0]
    frame_one.save(f"graph\\{gif}.gif", format="GIF", append_images=frames,
                   save_all=True, loop=0)
    for filename in os.listdir(f"temp_files//frames"):
        file_path = os.path.join(f"temp_files//frames", filename)
        try:
            if os.path.isfile(file_path):
                os.remove(file_path)
        except Exception as e:
            print(f'Error. {e}')
def convert_mp4_to_jpgs(gif):
    inputpath = f"temp_files\\videos\\{gif}.mp4"
    video_capture = cv2.VideoCapture(inputpath)
    still_reading, image = video_capture.read()
    frame_count = 0
    while still_reading:
        cv2.imwrite(f"temp_files//frames//frame_{frame_count:03d}.jpg", image)
        # read next image
        still_reading, image = video_capture.read()
        frame_count += 1
    convert(gif)
'''

def change_name(word):
    fullword = ""
    for let in word:
        if (let == "0"):
            fullword += 'z'
        elif (let == "1"):
            fullword += 'o'
        elif (let == "2"):
            fullword += 'tw'
        elif (let == "3"):
            fullword += 'th'
        elif (let == "4"):
            fullword += 'fo'
        elif (let == "5"):
            fullword += 'fi'
        elif (let == "6"):
            fullword += 'si'
        elif (let == "7"):
            fullword += 'se'
        elif (let == "8"):
            fullword += 'e'
        elif (let == "9"):
            fullword += 'n'
    return fullword

def merge(gif):
    gif_paths = ["temp_files\\videos\\trans.mp4", f"temp_files\\videos\\{gif}.mp4", "temp_files\\videos\\nah.mp4", "temp_files\\videos\\near.mp4"]  # Список изображени
    g1 = VideoFileClip(gif_paths[0])
    g2 = VideoFileClip(gif_paths[1])
    g3 = VideoFileClip(gif_paths[2])
    g4 = VideoFileClip(gif_paths[3])
    video = concatenate_videoclips([g1,g2,g3,g4], method="compose")
    video.write_videofile(f"graph\\{gif}.mp4")
    #convert_mp4_to_jpgs(gif)
def merge_bus_syms(nums):
    gifs = []
    gif_n = ""
    vfc = []
    for x in nums:
        gifs.append(f"temp_files\\videos\\{change_name(str(x))}.mp4")
        gif_n += change_name(str(x))
    for x in range(len(gifs)):
        vfc.append(VideoFileClip(gifs[x]))
    video = concatenate_videoclips(vfc, method = "compose")
    video.write_videofile(f"temp_files\\videos\\{gif_n}.mp4")
